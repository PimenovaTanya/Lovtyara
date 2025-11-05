import os
from dotenv import load_dotenv
from pathlib import Path

load_dotenv()

# Настройки бота
BOT_TOKEN = os.getenv('BOT_TOKEN')  # Имя переменной 'BOT_TOKEN'
ADMIN_IDS = [1485414455]  # Замените на ваш Telegram ID

# Настройки Google Sheets
SPREADSHEET_ID = os.getenv('SPREADSHEET_ID')  # Имя переменной 'SPREADSHEET_ID'
SERVICE_ACCOUNT_FILE = os.getenv('SERVICE_ACCOUNT_FILE')  # Имя переменной 'SERVICE_ACCOUNT_FILE'

# Преобразуем относительный путь в абсолютный
if SERVICE_ACCOUNT_FILE:
    SERVICE_ACCOUNT_FILE = Path(__file__).parent / SERVICE_ACCOUNT_FILE

# Названия листов
MAIN_SHEET_NAME = "Главная"