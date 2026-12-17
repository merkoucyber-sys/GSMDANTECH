import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from marketplace.order_services import process_due_supplier_orders


class Command(BaseCommand):
    help = "Process due supplier orders; leave manual or unclear results for staff review."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=5,
            help="Seconds to wait between queue checks.",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process the current due-order batch and exit.",
        )

    def handle(self, *args, **options):
        interval = options["interval"]
        if interval < 1:
            raise CommandError("--interval must be at least one second.")

        while True:
            close_old_connections()
            processed = process_due_supplier_orders()
            close_old_connections()
            if options["once"]:
                self.stdout.write(f"Checked due supplier orders: {processed}")
                return
            time.sleep(interval)
