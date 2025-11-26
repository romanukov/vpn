from django.core.management.base import BaseCommand

from tg_bot.bot import build_application


class Command(BaseCommand):
    help = "Запускает Telegram-бота в режиме polling"

    def handle(self, *args, **options):
        application = build_application()
        self.stdout.write(self.style.SUCCESS("[bot] starting polling..."))
        application.run_polling(close_loop=False)
