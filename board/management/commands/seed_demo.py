from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand, CommandError

DEMO_PASSWORD = "demo-pass-123"


class Command(BaseCommand):
    help = ("Create two demo accounts for a quick look: demo_user (regular) and demo_mod (moderator). "
            "Development only: the passwords are public, so it refuses to run when DEBUG=0.")

    def handle(self, *args, **opts):
        if not settings.DEBUG:
            raise CommandError("seed_demo creates accounts with a known password, so it only runs when DEBUG=1.")
        mods, _ = Group.objects.get_or_create(name=settings.MODERATOR_GROUP)
        for name, is_mod in (("demo_user", False), ("demo_mod", True)):
            user, created = User.objects.get_or_create(username=name)
            user.set_password(DEMO_PASSWORD)
            user.is_active = True
            user.save()
            (user.groups.add if is_mod else user.groups.remove)(mods)
            self.stdout.write(f"{'created' if created else 'reset  '} {name:10} password: {DEMO_PASSWORD}"
                              f"{'  (moderator)' if is_mod else ''}")
