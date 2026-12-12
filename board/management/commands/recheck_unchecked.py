from django.core.management.base import BaseCommand

from board.ai import run_check
from board.models import Comment


class Command(BaseCommand):
    help = "Retry the AI check for comments where it previously failed or timed out."

    def handle(self, *args, **opts):
        ids = list(Comment.objects.filter(ai_status="unchecked").values_list("id", flat=True))
        flagged = sum(1 for i in ids if run_check(i))
        self.stdout.write(f"Rechecked {len(ids)} comments, flagged {flagged}.")
