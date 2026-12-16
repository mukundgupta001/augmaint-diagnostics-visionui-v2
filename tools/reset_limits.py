"""Testing / admin: reset TODAY's trial limits (messages, report jobs, report machines, AI spend budget).

    uv run --no-project --with-requirements requirements.txt python tools/reset_limits.py            # everyone
    uv run --no-project --with-requirements requirements.txt python tools/reset_limits.py local-user # one user

Chats are NOT deleted (close them in the chat list). The cost ledger is kept; only the budget restarts from now.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rca import usage as US  # noqa: E402
from rca.chat import cfg  # noqa: E402
from rca.chat_store import ChatStore  # noqa: E402
from rca.config import Settings  # noqa: E402

user = sys.argv[1] if len(sys.argv) > 1 else None
s = Settings()
n = ChatStore(cfg()["limits"], s).reset_today(user)
US.reset_budget(user, s)
who = user or "everyone"
print(f"Reset today's limits for {who}: counters cleared for {n} user(s); AI budget restarts now.")
print("Spent since reset:", US.spent_today(user, s))
