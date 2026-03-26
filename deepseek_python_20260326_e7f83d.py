import asyncio
import logging
import os
from datetime import datetime, timedelta
from collections import defaultdict
from typing import Optional

from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import ChatMemberUpdated, ChatPermissions, BotCommand
from aiogram.enums import ChatType

# --- Конфигурация ---
# Используем переменные окружения для безопасности (рекомендуется для GitHub)
BOT_TOKEN = os.environ.get('BOT_TOKEN', "8387931402:AAF6j-tpSMfi5pgE6zXhd7ZXZ5r1t6ANZew")
RAID_TIMEOUT = 10  # секунд для отслеживания рейда
RAID_JOINS_LIMIT = 3  # порог срабатывания (3 человека за 10 сек)
SPAM_LIMIT = 5  # количество медиа/стикеров
SPAM_WINDOW = 60  # секунд для отслеживания спама
MUTE_DURATION = 300  # 5 минут в секундах

# Хранилища для отслеживания
raid_tracker = defaultdict(list)
spam_tracker = defaultdict(lambda: defaultdict(list))

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# --- Защита от рейда ---
@dp.chat_member()
async def anti_raid_handler(event: ChatMemberUpdated):
    """Автоматическая защита от рейда: банит новых участников при массовом входе"""
    if event.new_chat_member.status == "member" and event.old_chat_member.status in ["left", "kicked"]:
        chat_id = event.chat.id
        user = event.new_chat_member.user
        current_time = datetime.now()
        
        try:
            member = await bot.get_chat_member(chat_id, user.id)
            if member.is_chat_admin():
                return
        except:
            pass
        
        raid_tracker[chat_id].append((user.id, current_time))
        
        threshold = current_time - timedelta(seconds=RAID_TIMEOUT)
        raid_tracker[chat_id] = [(uid, ts) for uid, ts in raid_tracker[chat_id] if ts > threshold]
        
        if len(raid_tracker[chat_id]) >= RAID_JOINS_LIMIT:
            logging.warning(f"🚨 Обнаружен рейд в чате {chat_id}! Количество входов: {len(raid_tracker[chat_id])}")
            
            banned_count = 0
            for uid, timestamp in raid_tracker[chat_id]:
                try:
                    await bot.ban_chat_member(chat_id, uid)
                    await bot.unban_chat_member(chat_id, uid)
                    banned_count += 1
                    logging.info(f"Забанен участник {uid} при рейде")
                except Exception as e:
                    logging.error(f"Не удалось забанить {uid}: {e}")
            
            try:
                await bot.send_message(
                    chat_id, 
                    f"🛡️ **Raid Killer** обнаружил рейд!\n"
                    f"Заблокировано участников: {banned_count}\n"
                    f"Время: {current_time.strftime('%H:%M:%S')}",
                    parse_mode="Markdown"
                )
            except:
                pass
            
            raid_tracker[chat_id].clear()


# --- Антиспам на гифки и стикеры ---
@dp.message(lambda message: (message.sticker or message.animation) and message.chat.type != ChatType.PRIVATE)
async def anti_spam_media(message: types.Message):
    """Отслеживает стикеры и GIF, выдает мут при превышении лимита"""
    user_id = message.from_user.id
    chat_id = message.chat.id
    current_time = datetime.now()
    
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.is_chat_admin():
            return
    except:
        pass
    
    timestamps = spam_tracker[chat_id][user_id]
    
    threshold = current_time - timedelta(seconds=SPAM_WINDOW)
    spam_tracker[chat_id][user_id] = [ts for ts in timestamps if ts > threshold]
    
    spam_tracker[chat_id][user_id].append(current_time)
    
    if len(spam_tracker[chat_id][user_id]) >= SPAM_LIMIT:
        permissions = ChatPermissions(can_send_messages=False)
        try:
            until_date = datetime.now() + timedelta(seconds=MUTE_DURATION)
            await bot.restrict_chat_member(chat_id, user_id, permissions, until_date=until_date)
            
            await message.reply(
                f"🚫 Пользователь {message.from_user.full_name} получил мут на 5 минут за спам (стикеры/GIF).\n"
                f"Количество нарушений: {SPAM_LIMIT} за {SPAM_WINDOW} сек."
            )
            
            spam_tracker[chat_id][user_id] = []
            
            logging.info(f"Выдан мут пользователю {user_id} в чате {chat_id} за спам стикерами/GIF")
        except Exception as e:
            logging.error(f"Ошибка при выдаче мута: {e}")


# --- Команда ручной чистки новеньких ---
@dp.message(Command("cleanup"))
async def cleanup_new_members(message: types.Message):
    """Чистка новеньких за указанный период. Использование: /cleanup 10 (минут)"""
    chat_id = message.chat.id
    user_id = message.from_user.id
    
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("❌ Эта команда работает только в группах.")
        return
    
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if not member.is_chat_admin():
            await message.reply("❌ Эта команда доступна только администраторам группы.")
            return
    except Exception as e:
        await message.reply("❌ Ошибка проверки прав.")
        logging.error(f"Ошибка проверки прав: {e}")
        return
    
    args = message.text.split()
    if len(args) != 2 or not args[1].isdigit():
        await message.reply(
            "⚠️ **Использование:** `/cleanup <минуты>`\n"
            "**Пример:** `/cleanup 15` (удалит зашедших за последние 15 минут)\n"
            "**Диапазон:** от 5 до 60 минут",
            parse_mode="Markdown"
        )
        return
    
    minutes = int(args[1])
    if minutes < 5 or minutes > 60:
        await message.reply("⏳ Период должен быть от 5 до 60 минут.")
        return
    
    status_msg = await message.reply(f"🧹 Начинаю чистку новичков за последние {minutes} минут...")
    
    cutoff_time = datetime.now() - timedelta(minutes=minutes)
    removed_count = 0
    admin_count = 0
    
    try:
        async for member in bot.get_chat_members(chat_id):
            if member.status in ["member", "restricted"] and not member.is_chat_admin():
                joined_date = member.joined_date
                if joined_date and joined_date >= cutoff_time:
                    try:
                        await bot.ban_chat_member(chat_id, member.user.id)
                        await bot.unban_chat_member(chat_id, member.user.id)
                        removed_count += 1
                        
                        if removed_count % 10 == 0:
                            await status_msg.edit_text(
                                f"🧹 Чистка новичков за последние {minutes} минут...\n"
                                f"✅ Удалено: {removed_count}"
                            )
                    except Exception as e:
                        logging.error(f"Не удалось удалить {member.user.id}: {e}")
                elif joined_date and joined_date >= cutoff_time and member.is_chat_admin():
                    admin_count += 1
        
        result_text = (
            f"✅ **Чистка завершена!**\n\n"
            f"📊 **Статистика:**\n"
            f"• Удалено новичков: {removed_count}\n"
            f"• Пропущено администраторов: {admin_count}\n"
            f"• Период: последние {minutes} минут\n"
            f"• Время чистки: {cutoff_time.strftime('%H:%M:%S')} - {datetime.now().strftime('%H:%M:%S')}"
        )
        await status_msg.edit_text(result_text, parse_mode="Markdown")
        
    except Exception as e:
        await status_msg.edit_text("❌ Не удалось выполнить чистку. Убедитесь, что бот имеет права администратора и доступ к списку участников.")
        logging.error(f"Cleanup error: {e}")


# --- Команда /start и /help ---
@dp.message(Command("start", "help"))
async def send_help(message: types.Message):
    """Отправляет список возможностей бота"""
    help_text = (
        "🛡️ **Raid Killer Bot** — профессиональная защита от рейдов и спама\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "👥 **Автозащита от рейда:**\n"
        "• Автоматически банит новых участников\n"
        "• Срабатывает: 3+ человек за 10 секунд\n"
        "• Не трогает существующих участников\n\n"
        "🖼️ **Антиспам (GIF/Стикеры):**\n"
        "• Отслеживает гифки и стикеры\n"
        "• 5 сообщений за 60 секунд = мут на 5 минут\n"
        "• Автоматическое ограничение прав\n\n"
        "🧹 **Ручная чистка (для админов):**\n"
        "• `/cleanup [5-60]` — удаляет новичков\n"
        "• Пример: `/cleanup 15` (за 15 минут)\n"
        "• Работает в группах до 60 минут\n\n"
        "⚙️ **Требования к боту:**\n"
        "• Бот должен быть администратором\n"
        "• Права: ban users, restrict members\n"
        "• Добавьте бота в группу и выдайте права\n\n"
        "📊 **Статистика работы:**\n"
        "• Все действия логируются\n"
        "• Уведомления о рейдах в чат\n"
        "• Защита работает 24/7\n\n"
        "💡 **Совет:** Бот не трогает администраторов, так что вы можете спокойно пользоваться чатом."
    )
    
    if message.chat.type != ChatType.PRIVATE:
        await message.reply("📩 **Инструкция отправлена в личные сообщения!**", parse_mode="Markdown")
    
    try:
        await message.answer(help_text, parse_mode="Markdown")
    except:
        await message.answer(help_text)


# --- Команда для проверки статуса бота ---
@dp.message(Command("status"))
async def show_status(message: types.Message):
    """Показывает текущий статус защиты"""
    if message.chat.type == ChatType.PRIVATE:
        await message.reply("🔍 Бот работает и готов к защите ваших групп!")
        return
    
    chat_id = message.chat.id
    
    try:
        bot_member = await bot.get_chat_member(chat_id, bot.id)
        if not bot_member.is_chat_admin():
            await message.reply("⚠️ **Бот не является администратором!**\n\nПожалуйста, выдайте права администратора для корректной работы защиты.", parse_mode="Markdown")
            return
        
        status_text = (
            "🛡️ **Raid Killer - Статус защиты**\n\n"
            f"✅ **Бот в группе:** {message.chat.title}\n"
            f"✅ **Права администратора:** подтверждены\n\n"
            "**Активные защиты:**\n"
            "• Анти-рейд: 🟢 активен (3/10 сек)\n"
            "• Анти-спам GIF/стикеры: 🟢 активен (5/60 сек)\n"
            "• Ручная чистка: 🟢 доступна\n\n"
            "**Статистика трекеров:**\n"
            f"• Отслеживается чатов: {len(raid_tracker)}\n"
            f"• Активных спам-трекеров: {sum(len(users) for users in spam_tracker[chat_id].values())}\n\n"
            "🔧 **Команды:**\n"
            "• /help — список всех команд\n"
            "• /cleanup [мин] — чистка новичков\n"
            "• /status — этот статус"
        )
        await message.reply(status_text, parse_mode="Markdown")
        
    except Exception as e:
        await message.reply(f"❌ Ошибка проверки статуса: {str(e)}")
        logging.error(f"Status check error: {e}")


# --- Установка команд в меню бота ---
async def set_commands():
    """Устанавливает команды для меню бота"""
    commands = [
        BotCommand(command="start", description="Показать информацию о боте"),
        BotCommand(command="help", description="Помощь и список команд"),
        BotCommand(command="status", description="Статус защиты в группе"),
        BotCommand(command="cleanup", description="Чистка новеньких (админ)"),
    ]
    await bot.set_my_commands(commands)
    logging.info("Команды бота установлены")


# --- Обработка добавления бота в группу ---
@dp.my_chat_member()
async def on_bot_added(event: ChatMemberUpdated):
    """Приветствие при добавлении бота в группу"""
    if event.new_chat_member.status == "member" and event.old_chat_member.status in ["left", "kicked"]:
        chat_id = event.chat.id
        chat_title = event.chat.title or "Группа"
        
        welcome_text = (
            f"🛡️ **Raid Killer** активирован в группе **{chat_title}**!\n\n"
            f"✅ **Защита включена:**\n"
            f"• Анти-рейд: 3+ входа за 10 сек → автоматический бан\n"
            f"• Анти-спам: 5 GIF/стикеров за 60 сек → мут на 5 мин\n"
            f"• Ручная чистка: /cleanup [минуты]\n\n"
            f"📝 **Важно:** Убедитесь, что у бота есть права на бан и ограничение участников!"
        )
        
        try:
            await bot.send_message(chat_id, welcome_text, parse_mode="Markdown")
            logging.info(f"Бот добавлен в группу {chat_title} ({chat_id})")
        except Exception as e:
            logging.error(f"Не удалось отправить приветствие в {chat_id}: {e}")


# --- Запуск бота ---
async def main():
    """Главная функция запуска бота"""
    await set_commands()
    
    logging.info("🚀 Бот Raid Killer запущен и готов к работе!")
    logging.info(f"🤖 Имя бота: {(await bot.get_me()).full_name}")
    logging.info(f"🆔 ID бота: {(await bot.get_me()).id}")
    
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())