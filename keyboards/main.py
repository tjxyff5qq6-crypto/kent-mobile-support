from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton


CATEGORIES = {
    "support": "Техническая поддержка",
    "complaint": "Подать жалобу",
    "question": "Задать вопрос",
    "idea": "Предложить идею",
    "cooperation": "Сотрудничество",
}


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Техническая поддержка", callback_data="category:support")],
        [InlineKeyboardButton(text="⚠️ Подать жалобу", callback_data="category:complaint"),
         InlineKeyboardButton(text="❔ Задать вопрос", callback_data="category:question")],
        [InlineKeyboardButton(text="💡 Предложить идею", callback_data="category:idea"),
         InlineKeyboardButton(text="🤝 Сотрудничество", callback_data="category:cooperation")],
        [InlineKeyboardButton(text="📂 Мои обращения", callback_data="my_tickets")],
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
         InlineKeyboardButton(text="ℹ️ Информация", callback_data="information")],
    ])
