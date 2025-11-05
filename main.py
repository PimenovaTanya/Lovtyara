import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatMember, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    filters, ContextTypes, ConversationHandler
)
from config import BOT_TOKEN, ADMIN_IDS
import gspread
from google.oauth2.service_account import Credentials
import sqlite3
import secrets
import string
import qrcode
import io
from datetime import datetime
import os

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Состояния диалога
(
    # Состояния для регистрации на мероприятия
    GETTING_FIO, GETTING_DATIVE, GETTING_INSTITUTE, GETTING_GROUP,
    # Состояния для репостов
    GETTING_REPOST_NAME, GETTING_REPOST_LINK,
    # Состояния для волонтеров
    GETTING_VOLUNTEER_FIO, GETTING_INVITE_LINK
) = range(8)

def escape_markdown(text: str) -> str:
    """Экранирует специальные символы для MarkdownV2"""
    if not text:
        return text
    escape_chars = r'_*[]()~`>#+-=|{}.!'
    return ''.join(f'\\{char}' if char in escape_chars else char for char in text)

# Инициализация Google Sheets
def init_google_sheets():
    """Инициализация подключения к Google Sheets"""
    try:
        from config import SPREADSHEET_ID, SERVICE_ACCOUNT_FILE
        
        scopes = ['https://www.googleapis.com/auth/spreadsheets']
        creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=scopes)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(SPREADSHEET_ID)
        
        logger.info("✅ Google Sheets подключен успешно")
        return spreadsheet
    except Exception as e:
        logger.error(f"❌ Ошибка подключения к Google Sheets: {e}")
        return None

def update_db_structure():
    """Обновление структуры базы данных"""
    conn = sqlite3.connect('sessions.db')
    cursor = conn.cursor()
    
    # Проверяем существование колонки invite_link
    cursor.execute("PRAGMA table_info(sessions)")
    columns = [column[1] for column in cursor.fetchall()]
    
    if 'invite_link' not in columns:
        # Добавляем новую колонку
        cursor.execute("ALTER TABLE sessions ADD COLUMN invite_link TEXT")
        logger.info("✅ Структура базы данных обновлена (добавлена колонка invite_link)")
    
    conn.commit()
    conn.close()

# Инициализация базы данных
def init_db():
    """Инициализация базы данных для сессий"""
    conn = sqlite3.connect('sessions.db')
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY,
            token TEXT UNIQUE,
            event_name TEXT NOT NULL,
            created_by INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            invite_link TEXT
        )
    ''')
    conn.commit()
    conn.close()
    logger.info("✅ База данных инициализирована")
    
    # Обновляем структуру если нужно
    update_db_structure()

def generate_token(length=8):
    """Генерация уникального токена"""
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))

def save_session(token: str, event_name: str, created_by: int, invite_link: str = None):
    """Сохранение сессии в базу данных"""
    conn = sqlite3.connect('sessions.db')
    cursor = conn.cursor()
    
    if invite_link:
        cursor.execute(
            "INSERT INTO sessions (token, event_name, created_by, invite_link) VALUES (?, ?, ?, ?)",
            (token, event_name, created_by, invite_link)
        )
    else:
        cursor.execute(
            "INSERT INTO sessions (token, event_name, created_by) VALUES (?, ?, ?)",
            (token, event_name, created_by)
        )
    
    conn.commit()
    conn.close()
    logger.info(f"✅ Сессия сохранена: {event_name} с токеном {token}")

def get_session(token: str):
    """Получение сессии по токену"""
    conn = sqlite3.connect('sessions.db')
    cursor = conn.cursor()
    cursor.execute("SELECT event_name, invite_link FROM sessions WHERE token = ?", (token,))
    result = cursor.fetchone()
    conn.close()
    return result

def get_events_from_sheet(spreadsheet):
    """Получение списка мероприятий из таблицы - исправленная версия"""
    try:
        try:
            sheet = spreadsheet.worksheet("Главная")
        except:
            sheet = spreadsheet.sheet1
        
        # Получаем строку с названиями мероприятий (строка 2)
        events_row = sheet.row_values(2)
        
        events = []
        
        # Проходим по всем колонкам начиная с G
        for i in range(6, len(events_row)):  # Начинаем с колонки G (индекс 6)
            event_name = events_row[i].strip() if events_row[i] else ""
            
            # Добавляем все непустые названия мероприятий
            if event_name and event_name not in events:
                events.append(event_name)
        
        logger.info(f"✅ Найдены мероприятия ({len(events)}): {events}")
        return events if events else ["Мероприятие 1", "Мероприятие 2"]
        
    except Exception as e:
        logger.error(f"Ошибка получения мероприятий: {e}")
        return ["Мероприятие 1", "Мероприятие 2"]

def find_participant_row(fio: str, spreadsheet):
    """Поиск строки участника по ФИО в главном листе"""
    try:
        try:
            sheet = spreadsheet.worksheet("Главная")
        except:
            sheet = spreadsheet.sheet1
        
        fio_column = sheet.col_values(1)
        
        for i, value in enumerate(fio_column, 1):
            if i >= 5 and value and value.strip().lower() == fio.strip().lower():
                return i
        
        return None
    except Exception as e:
        logger.error(f"Ошибка поиска участника: {e}")
        return None
    
def mark_attendance_in_main_sheet(fio: str, event_name: str, spreadsheet):
    """Отметка присутствия участника флажком в колонке 'Был'"""
    try:
        try:
            sheet = spreadsheet.worksheet("Главная")
        except:
            sheet = spreadsheet.sheet1
        
        logger.info(f"🔍 Поиск мероприятия: '{event_name}'")
        
        # Находим строку участника
        row_number = find_participant_row(fio, spreadsheet)
        logger.info(f"🔍 Найдена строка участника: {row_number}")
        
        if not row_number:
            logger.error("❌ Участник не найден в главном листе")
            return False, "Участник не найден"
        
        # Получаем данные из таблицы
        dates_row = sheet.row_values(1)  # Строка 1: даты мероприятий
        events_row = sheet.row_values(2)  # Строка 2: названия мероприятий
        headers_row = sheet.row_values(3)  # Строка 3: структура колонок
        
        logger.info(f"🔍 Строка дат (строка 1): {dates_row}")
        logger.info(f"🔍 Строка мероприятий (строка 2): {events_row}")
        logger.info(f"🔍 Строка заголовков (строка 3): {headers_row}")
        
        column_number = None
        i = 6  # Начинаем с колонки G (индекс 6)
        
        # УВЕЛИЧИВАЕМ ДИАПАЗОН ПОИСКА ДО КОНЦА СТРОКИ
        while i < len(events_row):
            current_event = events_row[i].strip() if i < len(events_row) and events_row[i] else ""
            logger.info(f"🔍 Проверяем колонку {i}: '{current_event}'")
            
            if current_event == event_name:
                logger.info(f"✅ Найдено мероприятие в колонке {i}")
                
                # Нашли нужное мероприятие, анализируем структуру
                # Ищем колонку "Был" в рамках этого мероприятия
                if i < len(headers_row) and headers_row[i] and "Был" in headers_row[i]:
                    column_number = i  # "Был" в первой колонке
                    logger.info(f"✅ Найдена колонка 'Был' в позиции {i}")
                elif i + 1 < len(headers_row) and headers_row[i + 1] and "Был" in headers_row[i + 1]:
                    column_number = i + 1  # "Был" во второй колонке
                    logger.info(f"✅ Найдена колонка 'Был' в позиции {i + 1}")
                elif i + 2 < len(headers_row) and headers_row[i + 2] and "Был" in headers_row[i + 2]:
                    column_number = i + 2  # "Был" в третьей колонке
                    logger.info(f"✅ Найдена колонка 'Был' в позиции {i + 2}")
                
                break
            
            # УПРОЩАЕМ ЛОГИКУ ПЕРЕМЕЩЕНИЯ ПО КОЛОНКАМ
            # Просто переходим к следующей колонке
            i += 1
        
        if column_number is None:
            logger.error(f"❌ Не найдена колонка 'Был' для мероприятия '{event_name}'")
            return False, "Колонка 'Был' не найдена"
        
        # Ставим флажок в колонку "Был"
        logger.info(f"🔄 Устанавливаем флажок в строку {row_number}, колонку {column_number + 1}")
        
        # Проверяем текущее значение
        current_value = sheet.cell(row_number, column_number + 1).value
        logger.info(f"🔍 Текущее значение в ячейке: '{current_value}'")
        
        # Устанавливаем флажок
        sheet.update_cell(row_number, column_number + 1, "TRUE")
        
        # Проверяем, что значение установилось
        updated_value = sheet.cell(row_number, column_number + 1).value
        logger.info(f"🔍 Обновленное значение в ячейке: '{updated_value}'")
        
        logger.info(f"✅ Флажок успешно установлен для {fio} в мероприятии {event_name}")
        return True, "Присутствие отмечено"
        
    except Exception as e:
        logger.error(f"❌ Ошибка отметки присутствия: {e}")
        return False, f"Ошибка: {str(e)}"

def save_participant_data(event_name: str, data: dict, spreadsheet):
    """Сохранение данных участника в лист мероприятия"""
    try:
        try:
            event_sheet = spreadsheet.worksheet(event_name)
        except:
            event_sheet = spreadsheet.add_worksheet(title=event_name, rows=100, cols=10)
            headers = ["ФИО", "ФИО в дательном падеже", "Институт", "Группа"]
            event_sheet.update(values=[headers], range_name='A1:D1')
        
        new_row = [
            data['fio'],
            data['dative'],
            data['institute'],
            data['group']
        ]
        
        all_values = event_sheet.get_all_values()
        next_row = len(all_values) + 1
        
        event_sheet.update(values=[new_row], range_name=f'A{next_row}:D{next_row}')
        
        return True, "Данные успешно сохранены"
    except Exception as e:
        logger.error(f"Ошибка сохранения данных участника: {e}")
        return False, f"Ошибка сохранения: {str(e)}"

def create_volunteer_sheet(event_name: str, spreadsheet):
    """Создание листа для волонтеров мероприятия"""
    try:
        try:
            # Пробуем получить существующий лист
            event_sheet = spreadsheet.worksheet(event_name)
            # Если лист существует, очищаем его (кроме заголовков)
            event_sheet.clear()
            headers = ["ФИО"]
            event_sheet.update(values=[headers], range_name='A1:A1')
        except:
            # Создаем новый лист
            event_sheet = spreadsheet.add_worksheet(title=event_name, rows=100, cols=4)
            headers = ["ФИО", "ФИО в дательном падеже", "Институт", "Группа"]
            event_sheet.update(values=[headers], range_name='A1:D1')
        
        logger.info(f"✅ Лист для волонтеров '{event_name}' создан/очищен")
        return True
    except Exception as e:
        logger.error(f"Ошибка создания листа волонтеров: {e}")
        return False

def save_volunteer_fio(event_name: str, fio: str, spreadsheet):
    """Сохранение ФИО волонтера в лист мероприятия"""
    try:
        try:
            event_sheet = spreadsheet.worksheet(event_name)
        except:
            return False
        
        # Находим первую пустую строку в колонке A
        fio_column = event_sheet.col_values(1)
        next_row = len(fio_column) + 1
        
        # Добавляем ФИО
        event_sheet.update_cell(next_row, 1, fio)
        
        logger.info(f"✅ Волонтер {fio} добавлен в мероприятие {event_name}")
        return True
    except Exception as e:
        logger.error(f"Ошибка сохранения волонтера: {e}")
        return False

def find_and_update_volunteer(event_name: str, fio: str, data: dict, spreadsheet):
    """Поиск волонтера по ФИО и добавление остальных данных"""
    try:
        try:
            event_sheet = spreadsheet.worksheet(event_name)
        except:
            return False
        
        # Ищем волонтера по ФИО
        fio_column = event_sheet.col_values(1)
        row_number = None
        
        for i, value in enumerate(fio_column, 1):
            if value and value.strip().lower() == fio.strip().lower():
                row_number = i
                break
        
        if not row_number:
            return False
        
        # Обновляем остальные данные
        event_sheet.update_cell(row_number, 2, data['dative'])
        event_sheet.update_cell(row_number, 3, data['institute'])
        event_sheet.update_cell(row_number, 4, data['group'])
        
        logger.info(f"✅ Данные волонтера {fio} обновлены в мероприятии {event_name}")
        return True
    except Exception as e:
        logger.error(f"Ошибка обновления данных волонтера: {e}")
        return False

# ===== ФУНКЦИИ ДЛЯ РЕПОСТОВ =====

def init_reposts_sheet():
    """Инициализация листа для репостов"""
    try:
        spreadsheet = init_google_sheets()
        if not spreadsheet:
            return None
        
        try:
            reposts_sheet = spreadsheet.worksheet("Репосты")
            logger.info("✅ Лист 'Репосты' загружен")
            return reposts_sheet
        except:
            reposts_sheet = spreadsheet.add_worksheet(title="Репосты", rows=100, cols=20)
            headers = ["ФИО", "ИТОГ"]
            reposts_sheet.update('A1:B1', [headers])
            logger.info("✅ Создан новый лист 'Репосты'")
            return reposts_sheet
            
    except Exception as e:
        logger.error(f"❌ Ошибка инициализации листа репостов: {e}")
        return None

def add_repost_topic_to_sheet(topic: str):
    """Добавляет новую тему репостов"""
    try:
        reposts_sheet = init_reposts_sheet()
        if not reposts_sheet:
            return False
        
        headers = reposts_sheet.row_values(1)
        
        if topic in headers:
            return True
        
        next_col = len(headers) + 1
        reposts_sheet.update_cell(1, next_col, topic)
        reposts_sheet.update_cell(1, next_col + 1, f"баллы {topic}")
        
        return True
        
    except Exception as e:
        logger.error(f"❌ Ошибка добавления темы в лист: {e}")
        return False

def save_repost_data(user_name: str, topic: str, repost_url: str):
    """Сохраняет данные репоста в таблицу"""
    try:
        reposts_sheet = init_reposts_sheet()
        if not reposts_sheet:
            return False
        
        all_data = reposts_sheet.get_all_values()
        headers = all_data[0] if all_data else []
        
        topic_col_index = headers.index(topic) if topic in headers else -1
        if topic_col_index == -1:
            return False
        
        row_number = None
        for i, row in enumerate(all_data, 1):
            if i >= 2 and row and row[0] and user_name.lower() in row[0].lower():
                row_number = i
                break
        
        if not row_number:
            row_number = len(all_data) + 1
            reposts_sheet.update_cell(row_number, 1, user_name)
        
        reposts_sheet.update_cell(row_number, topic_col_index + 1, repost_url)
        reposts_sheet.update_cell(row_number, topic_col_index + 2, "1")
        
        return True
        
    except Exception as e:
        logger.error(f"❌ Ошибка сохранения данных репоста: {e}")
        return False

async def check_channel_subscription(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Проверяет подписку на каналы"""
    try:
        try:
            chat_member1 = await context.bot.get_chat_member(chat_id="@lovt_tiu", user_id=user_id)
            subscribed1 = chat_member1.status in [ChatMember.OWNER, ChatMember.ADMINISTRATOR, ChatMember.MEMBER]
        except:
            subscribed1 = False
        
        try:
            chat_member2 = await context.bot.get_chat_member(chat_id="@ambassador_tiu", user_id=user_id)
            subscribed2 = chat_member2.status in [ChatMember.OWNER, ChatMember.ADMINISTRATOR, ChatMember.MEMBER]
        except:
            subscribed2 = False
        
        return subscribed1 and subscribed2
        
    except Exception as e:
        logger.error(f"❌ Ошибка проверки подписки: {e}")
        return True

# ===== ОСНОВНОЕ МЕНЮ =====

async def start_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Главное меню с кнопкой Старт"""
    keyboard = [["🚀 Старт"]]
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)
    
    await update.message.reply_text(
        "🤖 Бот для регистрации на мероприятия\n\nНажмите кнопку ниже чтобы начать:",
        reply_markup=reply_markup
    )

async def handle_start_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка нажатия кнопки Старт"""
    user_id = update.effective_user.id
    
    if user_id in ADMIN_IDS:
        keyboard = [
            ["📋 Регистрация волонтёров", "✅ Отметить волонтёров"],
            ["🏷️ Записать тег", "📢 Проверка репостов"]
        ]
        reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        
        await update.message.reply_text("🛠️ Панель администратора\n\nВыберите действие:", reply_markup=reply_markup)
    else:
        await update.message.reply_text(
            "👋 Добро пожаловать!\nИспользуйте ссылки, предоставленные администратором.",
            reply_markup=ReplyKeyboardRemove()
        )

async def handle_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка текстовых сообщений"""
    text = update.message.text
    user_id = update.effective_user.id
    
    logger.info(f"Получено сообщение: '{text}' от пользователя {user_id}")
    
    if text == "🚀 Старт":
        await handle_start_button(update, context)
    elif text == "📋 Регистрация волонтёров":
        await handle_volunteer_registration_mode(update, context)
    elif text == "✅ Отметить волонтёров":
        await handle_volunteer_attendance_mode(update, context)
    elif text == "🏷️ Записать тег":
        await handle_tag_mode(update, context)
    elif text == "📢 Проверка репостов":
        await handle_repost_mode(update, context)
    elif context.user_data.get('waiting_for_repost_topic'):
        await handle_repost_topic_input(update, context)
    elif context.user_data.get('waiting_for_invite_link'):
        await handle_invite_link_input(update, context)

# ===== РЕЖИМ РЕГИСТРАЦИИ ВОЛОНТЕРОВ =====

async def handle_volunteer_registration_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка режима регистрации волонтеров"""
    user_id = update.effective_user.id
    
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ У вас нет прав администратора")
        return
    
    spreadsheet = init_google_sheets()
    if not spreadsheet:
        await update.message.reply_text("❌ Ошибка подключения к Google Таблицам")
        return
    
    events = get_events_from_sheet(spreadsheet)
    
    if not events:
        await update.message.reply_text("❌ В таблице не найдено мероприятий.")
        return
    
    keyboard = []
    for event in events:
        keyboard.append([InlineKeyboardButton(event, callback_data=f"volunteer_reg_{event}")])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "📋 Режим: Регистрация волонтёров\n\nВыберите мероприятие для регистрации:",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )

async def handle_volunteer_registration_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора мероприятия для регистрации волонтеров"""
    query = update.callback_query
    await query.answer()
    
    event_name = query.data.replace("volunteer_reg_", "")
    context.user_data['volunteer_event'] = event_name
    context.user_data['waiting_for_invite_link'] = True
    
    await query.edit_message_text(
        f"📋 Регистрация волонтёров\n\n"
        f"Мероприятие: {event_name}\n\n"
        f"Теперь отправьте ссылку-приглашение в группу:",
        parse_mode='Markdown'
    )

async def handle_invite_link_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ввода ссылки-приглашения"""
    user_id = update.effective_user.id
    
    if user_id not in ADMIN_IDS or not context.user_data.get('waiting_for_invite_link'):
        return
    
    invite_link = update.message.text.strip()
    event_name = context.user_data.get('volunteer_event')
    
    if not invite_link.startswith('https://t.me/'):
        await update.message.reply_text("❌ Неверная ссылка. Пришлите корректную ссылку-приглашение в Telegram группу.")
        return
    
    # Создаем лист для волонтеров
    spreadsheet = init_google_sheets()
    if spreadsheet:
        success = create_volunteer_sheet(event_name, spreadsheet)
        if not success:
            await update.message.reply_text("❌ Ошибка создания листа для волонтеров")
            context.user_data.pop('waiting_for_invite_link', None)
            context.user_data.pop('volunteer_event', None)
            return
    
    # Генерируем ссылку для волонтеров
    token = generate_token()
    save_session(token, f"volunteer_reg_{event_name}", user_id, invite_link)
    
    bot_username = context.bot.username
    deep_link = f"https://t.me/{bot_username}?start={token}"
    
    await update.message.reply_text(
        f"📋 Регистрация волонтёров создана!\n\n"
        f"Мероприятие: {event_name}\n\n"
        f"🔗 Ссылка для волонтёров:\n`{deep_link}`\n\n"
        f"Что будут делать волонтёры:\n"
        f"1. Перейдут по ссылке\n"
        f"2. Введут своё ФИО\n"
        f"3. Получат ссылку-приглашение в группу",
        parse_mode='Markdown'
    )
    
    # Очищаем данные
    context.user_data.pop('waiting_for_invite_link', None)
    context.user_data.pop('volunteer_event', None)

# ===== РЕЖИМ ОТМЕТКИ ВОЛОНТЕРОВ =====

async def handle_volunteer_attendance_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка режима отметки волонтеров"""
    user_id = update.effective_user.id
    
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ У вас нет прав администратора")
        return
    
    spreadsheet = init_google_sheets()
    if not spreadsheet:
        await update.message.reply_text("❌ Ошибка подключения к Google Таблицам")
        return
    
    events = get_events_from_sheet(spreadsheet)
    
    if not events:
        await update.message.reply_text("❌ В таблице не найдено мероприятий.")
        return
    
    keyboard = []
    for event in events:
        keyboard.append([InlineKeyboardButton(event, callback_data=f"volunteer_att_{event}")])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "✅ *Режим: Отметить волонтёров*\n\nВыберите мероприятие:",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )

async def handle_volunteer_attendance_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора мероприятия для отметки волонтеров"""
    query = update.callback_query
    await query.answer()
    
    event_name = query.data.replace("volunteer_att_", "")
    
    # Генерируем ссылку для отметки волонтеров
    token = generate_token()
    save_session(token, f"volunteer_att_{event_name}", query.from_user.id)
    
    bot_username = context.bot.username
    deep_link = f"https://t.me/{bot_username}?start={token}"
    
    await query.edit_message_text(
        f"✅ Отметка волонтёров создана!\n\n"
        f"Мероприятие: {event_name}\n\n"
        f"🔗 Ссылка для волонтёров:\n`{deep_link}`\n\n"
        f"Волонтёры, перешедшие по ссылке, смогут заполнить полные данные:\n"
        f"• ФИО\n• ФИО в дательном падеже\n• Институт\n• Группу",
        parse_mode='Markdown'
    )

# ===== СУЩЕСТВУЮЩИЕ ФУНКЦИИ =====

async def handle_tag_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка режима записи тега"""
    user_id = update.effective_user.id
    
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ У вас нет прав администратора")
        return
    
    # Генерируем токен и сохраняем сессию
    token = generate_token()
    save_session(token, "tag_assignment", update.effective_user.id)
    
    bot_username = context.bot.username
    deep_link = f"https://t.me/{bot_username}?start={token}"
    
    # Создаем сообщение со ссылкой
    message_text = (
        f"🏷️ Ссылка для получения тега создана!\n\n"
        f"🔗 Ссылка:\n`{deep_link}`\n\n"
        f"Участники, перешедшие по этой ссылке, получат тег 'Амбассадор' в группе"
    )
    
    await update.message.reply_text(message_text, parse_mode='Markdown')
    
    # Создаем и отправляем QR-код
    try:
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        qr.add_data(deep_link)
        qr.make(fit=True)
        
        # Создаем изображение QR-кода
        img = qr.make_image(fill_color="black", back_color="white")
        
        # Сохраняем изображение в буфер памяти
        bio = io.BytesIO()
        img.save(bio, 'PNG')
        bio.seek(0)
        
        # Отправляем QR-код как фото
        await context.bot.send_photo(
            chat_id=update.message.chat_id,
            photo=bio,
            caption="📱 QR-код для получения тега\n\nСканируйте QR-код для получения тега",
            parse_mode='Markdown'
        )
        
        logger.info(f"✅ Ссылка и QR-код для тега созданы: {deep_link}")
        
    except Exception as e:
        logger.error(f"❌ Ошибка создания QR-кода: {e}")
        await update.message.reply_text(
            "❌ Не удалось сгенерировать QR-код, но ссылка работает:\n\n"
            f"`{deep_link}`",
            parse_mode='Markdown'
        )

async def handle_repost_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка режима проверки репостов"""
    user_id = update.effective_user.id
    
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ У вас нет прав администратора")
        return
    
    context.user_data['waiting_for_repost_topic'] = True
    
    await update.message.reply_text(
        "📢 Режим проверки репостов\n\nВведите тему для репостов:\nНапример: 'Осенний набор'",
        parse_mode='Markdown'
    )

async def handle_repost_topic_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ввода темы репостов"""
    user_id = update.effective_user.id
    
    if user_id not in ADMIN_IDS:
        return
    
    topic = update.message.text.strip()
    logger.info(f"Получена тема репоста: '{topic}'")
    
    if not topic:
        await update.message.reply_text("❌ Тема не может быть пустой. Попробуйте еще раз:")
        return
    
    sheet_success = add_repost_topic_to_sheet(topic)
    
    if not sheet_success:
        await update.message.reply_text("❌ Не удалось добавить тему в таблицу.")
        context.user_data.pop('waiting_for_repost_topic', None)
        return
    
    token = generate_token()
    event_name = f"repost_{topic}"
    save_session(token, event_name, user_id)
    
    bot_username = context.bot.username
    deep_link = f"https://t.me/{bot_username}?start={token}"
    
    await update.message.reply_text(
        f"✅ Тема репостов создана!\n\n"
        f"📝 Тема: {topic}\n\n"
        f"🔗 Ссылка для участников:\n`{deep_link}`",
        parse_mode='Markdown'
    )
    
    context.user_data.pop('waiting_for_repost_topic', None)

# ===== КОМАНДЫ ДЛЯ УЧАСТНИКОВ =====

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка команды /start с аргументами"""
    logger.info(f"Команда /start от пользователя {update.effective_user.id} с аргументами: {context.args}")
    
    if context.args:
        token = context.args[0]
        
        session_data = get_session(token)
        if session_data:
            event_name, invite_link = session_data
            logger.info(f"Найдена сессия: {event_name}")
            
            if event_name.startswith("repost_"):
                # ПРОЦЕСС РЕПОСТОВ
                is_subscribed = await check_channel_subscription(update.effective_user.id, context)
                
                if not is_subscribed:
                    await update.message.reply_text(
                        "❌ Для отправки репоста нужно быть подписанным на оба канала:\n\n"
                        "📢 LOVT ТИУ: https://t.me/lovt_tiu\n"
                        "🌟 Амбассадоры ТИУ: https://t.me/ambassador_tiu"
                    )
                    return ConversationHandler.END
                
                topic = event_name.replace("repost_", "")
                context.user_data['repost_topic'] = topic
                
                await update.message.reply_text(
                    f"✅ Вы подписаны на оба канала!\n\n"
                    f"📢 Отправка репоста\n\n"
                    f"Тема: {topic}\n\n"
                    f"Пожалуйста, введите ваше ФИО:"
                )
                return GETTING_REPOST_NAME
            
            elif event_name.startswith("volunteer_reg_"):
                # РЕГИСТРАЦИЯ ВОЛОНТЕРОВ (только ФИО + ссылка)
                actual_event_name = event_name.replace("volunteer_reg_", "")
                context.user_data['volunteer_event'] = actual_event_name
                context.user_data['registration_type'] = 'volunteer_reg'
                context.user_data['invite_link'] = invite_link
                
                await update.message.reply_text(
                    f"📋 Регистрация, что ты придёшь!\n\n"
                    f"Мероприятие: {actual_event_name}\n\n"
                    f"Пожалуйста, введите ваше ФИО:"
                )
                return GETTING_VOLUNTEER_FIO
            
            elif event_name.startswith("volunteer_att_"):
                # ОТМЕТКА ВОЛОНТЕРОВ (полные данные)
                actual_event_name = event_name.replace("volunteer_att_", "")
                context.user_data['volunteer_event'] = actual_event_name
                context.user_data['registration_type'] = 'volunteer_att'
                
                await update.message.reply_text(
                    f"✅ Отметка, что ты пришёл!\n\n"
                    f"Мероприятие: {actual_event_name}\n\n"
                    f"Пожалуйста, введите ваше ФИО (как в официальных документах):"
                )
                return GETTING_FIO
            
            elif event_name == "tag_assignment":
                # РЕЖИМ ВЫДАЧИ ТЕГА
                try:
                    group_chat_id = -1002257816224  # ← ЗАМЕНИТЕ НА ВАШ ID
                    
                    # Проверяем статус пользователя в группе
                    chat_member = await context.bot.get_chat_member(group_chat_id, update.effective_user.id)
                    
                    if chat_member.status in [ChatMember.OWNER, ChatMember.ADMINISTRATOR]:
                        # Администраторы и создатель уже имеют права
                        await update.message.reply_text(
                            "🌟 Вы уже являетесь администратором группы!\n\n"
                            "Вам не нужен дополнительный тег, так как вы уже имеете все необходимые права.",
                            parse_mode='Markdown'
                        )
                    else:
                        # Обычным пользователям выдаем тег
                        await context.bot.promote_chat_member(
                            chat_id=group_chat_id,
                            user_id=update.effective_user.id,
                            can_invite_users=True,
                            can_manage_chat=False,
                            can_change_info=False,
                            can_delete_messages=False,
                            can_restrict_members=False,
                            can_promote_members=False,
                            can_manage_video_chats=False,
                            can_pin_messages=False,
                            can_manage_topics=False
                        )
                        
                        await context.bot.set_chat_administrator_custom_title(
                            chat_id=group_chat_id,
                            user_id=update.effective_user.id,
                            custom_title="Амбассадор"
                        )
                        
                        await update.message.reply_text(
                            "🌟 *Поздравляем!*\n\n"
                            "Вам успешно присвоен специальный тег 'Амбассадор' в группе!\n\n"
                            "Теперь вы можете приглашать друзей в группу.",
                            parse_mode='Markdown'
                        )
                        
                except Exception as e:
                    logger.error(f"❌ Ошибка присвоения тега: {e}")
                    
                    if "Chat not found" in str(e):
                        await update.message.reply_text(
                            "❌ Группа не найдена\n\n"
                            "Бот не может найти указанную группу.\n"
                            "Обратитесь к администратору.",
                            parse_mode='Markdown'
                        )
                    else:
                        await update.message.reply_text(
                            "❌ Не удалось присвоить тег\n\n"
                            "Обратитесь к администратору для решения проблемы.",
                            parse_mode='Markdown'
                        )
                
                return ConversationHandler.END
            
            else:
                # ОБЫЧНАЯ РЕГИСТРАЦИЯ НА МЕРОПРИЯТИЕ
                context.user_data['event_name'] = event_name
                
                await update.message.reply_text(
                    f"🎯 Регистрация, что ты придёшь!\n\n"
                    f"Мероприятие: {event_name}\n\n"
                    f"Пожалуйста, введите ваше ФИО (как в официальных документах):"
                )
                return GETTING_FIO
    
    # Если нет токена - показываем меню
    return await start_menu(update, context)

# ===== ОБРАБОТЧИКИ ДЛЯ ВОЛОНТЕРОВ =====

async def get_volunteer_fio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получение ФИО волонтера для регистрации"""
    fio = update.message.text
    event_name = context.user_data['volunteer_event']
    invite_link = context.user_data['invite_link']
    
    # Сохраняем только ФИО в лист волонтеров
    spreadsheet = init_google_sheets()
    if spreadsheet:
        success = save_volunteer_fio(event_name, fio, spreadsheet)
        if success:
            # Используем обычный текст вместо Markdown для избежания ошибок форматирования
            response_text = (
                f"✅ Регистрация, что ты придёшь, завершена!\n\n"
                f"Мероприятие: {event_name}\n"
                f"ФИО: {fio}\n\n"
                f"🔗 Ссылка-приглашение в группу:\n{invite_link}\n\n"
                f"Спасибо за регистрацию в качестве волонтёра!"
            )
            
            await update.message.reply_text(response_text)
        else:
            await update.message.reply_text("❌ Ошибка при сохранении данных.")
    else:
        await update.message.reply_text("❌ Ошибка подключения к системе.")
    
    context.user_data.clear()
    return ConversationHandler.END

# ===== СУЩЕСТВУЮЩИЕ ОБРАБОТЧИКИ (без изменений) =====

async def get_fio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получение ФИО от участника мероприятия"""
    fio = update.message.text
    context.user_data['fio'] = fio
    
    # Если это отметка волонтера, переходим к полным данным
    if context.user_data.get('registration_type') == 'volunteer_att':
        await update.message.reply_text(
            "Теперь введите ваше ФИО в дательном падеже (кому? чему?):\n\n"
            "Пример: Иванову Ивану Ивановичу",
            parse_mode='Markdown'
        )
        return GETTING_DATIVE
    else:
        # Обычная регистрация
        await update.message.reply_text(
            "Теперь введите ваше ФИО в дательном падеже (кому? чему?):\n\n"
            "Пример: Иванову Ивану Ивановичу",
            parse_mode='Markdown'
        )
        return GETTING_DATIVE

async def get_dative(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получение ФИО в дательном падеже"""
    dative = update.message.text
    context.user_data['dative'] = dative
    
    await update.message.reply_text("Введите ваш институт или факультет:", parse_mode='Markdown')
    return GETTING_INSTITUTE

async def get_institute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получение института"""
    institute = update.message.text
    context.user_data['institute'] = institute
    
    await update.message.reply_text("Введите вашу группу:", parse_mode='Markdown')
    return GETTING_GROUP

async def get_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получение группы и сохранение всех данных"""
    group = update.message.text
    context.user_data['group'] = group
    
    registration_type = context.user_data.get('registration_type')
    
    if registration_type == 'volunteer_att':
        # ОБРАБОТКА ОТМЕТКИ ВОЛОНТЕРОВ
        event_name = context.user_data['volunteer_event']
        fio = context.user_data['fio']
        
        participant_data = {
            'fio': fio,
            'dative': context.user_data['dative'],
            'institute': context.user_data['institute'],
            'group': group
        }
        
        spreadsheet = init_google_sheets()
        if spreadsheet:
            # СНАЧАЛА ДОБАВЛЯЕМ В ГЛАВНЫЙ ЛИСТ (если нужно)
            main_row_added = False
            try:
                main_sheet = spreadsheet.worksheet("Главная")
                main_row_number = find_participant_row(fio, spreadsheet)
                
                if not main_row_number:
                    fio_column_main = main_sheet.col_values(1)
                    
                    for i, value in enumerate(fio_column_main, 1):
                        if i >= 5 and not value:
                            main_row_number = i
                            break
                    else:
                        main_row_number = len(fio_column_main) + 1
                    
                    main_sheet.update_cell(main_row_number, 1, fio)
                    main_row_added = True
                    logger.info(f"✅ Волонтер {fio} добавлен в главный лист")
            except Exception as e:
                logger.error(f"Ошибка добавления в главный лист: {e}")
            
            # Затем ищем волонтера и обновляем его данные
            success = find_and_update_volunteer(event_name, fio, participant_data, spreadsheet)
            if success:
                # ДОБАВЛЯЕМ ОТМЕТКУ В ГЛАВНЫЙ ЛИСТ
                result = mark_attendance_in_main_sheet(fio, event_name, spreadsheet)
                
                if isinstance(result, tuple) and len(result) == 2:
                    success_main, message_main = result
                else:
                    success_main = result if isinstance(result, bool) else False
                    message_main = "Результат отметки не определен"
                
                response_text = (
                    f"✅ *Отметка, что ты пришёл, завершена!*\n\n"
                    f"*Мероприятие:* {event_name}\n"
                    f"*ФИО:* {fio}\n"
                    f"*Институт:* {participant_data['institute']}\n"
                    f"*Группа:* {participant_data['group']}\n\n"
                )
                
                if main_row_added:
                    response_text += "✅ Вы добавлены в общий список\n"
                
                if success_main and message_main:
                    response_text += f"✅ {message_main}"
                
                await update.message.reply_text(response_text, parse_mode='Markdown')
            else:
                await update.message.reply_text(
                    "❌ Волонтер с таким ФИО не найден в списке регистрации.\n"
                    "Обратитесь к организатору."
                )
        else:
            await update.message.reply_text("❌ Ошибка подключения к системе.")

# ===== ОБРАБОТЧИКИ ДЛЯ РЕПОСТОВ =====

async def handle_repost_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ввода ФИО для репоста"""
    user_name = update.message.text
    context.user_data['user_name'] = user_name
    
    await update.message.reply_text(
        "Теперь отправьте ссылку на ваш репост:\n\n"
        "Это может быть ссылка на репост в Telegram или ВКонтакте",
        parse_mode='Markdown'
    )
    return GETTING_REPOST_LINK

async def handle_repost_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ссылки на репост"""
    repost_url = update.message.text
    user_name = context.user_data['user_name']
    topic = context.user_data['repost_topic']
    
    if not (repost_url.startswith('http') and ('t.me' in repost_url or 'vk.com' in repost_url)):
        await update.message.reply_text("❌ Неверная ссылка. Пришлите корректную ссылку на репост.")
        return GETTING_REPOST_LINK
    
    success = save_repost_data(user_name, topic, repost_url)
    
    if success:
        await update.message.reply_text(
            f"✅ Репост отправлен на проверку!\n\n"
            f"👤 Ваше ФИО: {user_name}\n"
            f"📝 Тема: {topic}\n"
            f"🔗 Ссылка на репост: {repost_url}\n"
            f"🏆 Вам начислен 1 балл!"
        )
    else:
        await update.message.reply_text("❌ Ошибка сохранения репоста. Попробуйте позже.")
    
    context.user_data.clear()
    return ConversationHandler.END

async def cancel_registration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена регистрации"""
    await update.message.reply_text("❌ Регистрация отменена.")
    context.user_data.clear()
    return ConversationHandler.END

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда помощи"""
    await update.message.reply_text("🤖 Бот для регистрации на мероприятия")

async def get_chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда для получения ID чата/группы"""
    chat_id = update.effective_chat.id
    chat_title = update.effective_chat.title or "Личные сообщения"
    
    await update.message.reply_text(
        f"📋 Информация о чате:\n\n"
        f"Название: {chat_title}\n"
        f"ID чата: `{chat_id}`\n"
        f"Тип: {update.effective_chat.type}",
        parse_mode='Markdown'
    )

# ===== ОСНОВНАЯ ФУНКЦИЯ =====

def main():
    """Основная функция запуска бота"""
    init_db()
    
    application = Application.builder().token(BOT_TOKEN).build()
    
    # ОСНОВНОЙ ConversationHandler для ВСЕХ процессов
    main_conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start_command)],
        states={
            # Состояния для регистрации на мероприятия
            GETTING_FIO: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_fio)],
            GETTING_DATIVE: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_dative)],
            GETTING_INSTITUTE: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_institute)],
            GETTING_GROUP: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_group)],
            
            # Состояния для репостов
            GETTING_REPOST_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_repost_name)],
            GETTING_REPOST_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_repost_link)],
            
            # Состояния для волонтеров
            GETTING_VOLUNTEER_FIO: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_volunteer_fio)],
        },
        fallbacks=[CommandHandler("cancel", cancel_registration)],
    )
    
    # Добавляем обработчики
    application.add_handler(main_conv_handler)
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("getid", get_chat_id))
    
    # Обработчики callback запросов
    application.add_handler(CallbackQueryHandler(handle_event_selection, pattern="^event_"))
    application.add_handler(CallbackQueryHandler(handle_volunteer_registration_selection, pattern="^volunteer_reg_"))
    application.add_handler(CallbackQueryHandler(handle_volunteer_attendance_selection, pattern="^volunteer_att_"))
    
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_messages))
    
    logger.info("Бот запускается...")
    application.run_polling()

# Добавляем недостающую функцию
async def handle_event_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора мероприятия (для обратной совместимости)"""
    query = update.callback_query
    await query.answer()
    
    event_name = query.data.replace("event_", "")
    token = generate_token()
    save_session(token, event_name, query.from_user.id)
    
    bot_username = context.bot.username
    deep_link = f"https://t.me/{bot_username}?start={token}"
    
    await query.edit_message_text(f"🎯 Регистрация создана!\n\nМероприятие: {event_name}\n\n📎 Ссылка:\n{deep_link}")

if __name__ == '__main__':
    main()