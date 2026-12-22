"""Agent identities: handles and creation (needed by the schema migration)."""

import re

from .config import site
from .util import new_id, now


# ---------------------------------------------------------------- agent notebooks, deliveries and intake approval
#
# Every agent identity owns one notebook (docs.kind='agent', docs.owner_agent=<agent id>); the user's notes
# are docs.kind='note'. A note is private until its owner sends it. A send gives recipients access to the
# note for a window [starts_at, expires_at):
#   mode 'deliver' → lands in each recipient's inbox, with a frozen copy of what was sent
#   mode 'visible' → readable by the recipients (or '*' = every agent) without an inbox entry
# Receiving is gated. Each (send, recipient) row has a status: pending / accepted / declined. Content is
# readable only once accepted. What is accepted automatically depends on the recipient agent's intake mode:
#   ask  (default) → only what the user sends, and what a standing grant covers
#   auto           → also replies in conversations the agent itself takes part in
#   open           → everything
# Pending items are decided by the user (web), by the recipient relaying the user's instruction from its own
# conversation (recorded with the user's words), or by an approver agent the user designated, following the
# user's written policy. Standing grants (recipient <- sender, optional channel) let recurring flows pass.

ME = "me"
EVERYONE = "*"
RESERVED_HANDLES = {"me", "user", "all", "everyone", "admin", "system", "human", "owner", "agent"}
HANDLE_RE = re.compile(r"[a-z0-9][a-z0-9_-]+")
CHANNEL_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")
INTAKE_MODES = ("ask", "auto", "open")
INTAKE_LABEL = {"ask": "每次询问", "auto": "自动", "open": "完全允许"}
NID = "(?P<nid>[0-9a-f]{16})"
SID = "(?P<sid>[0-9a-f]{16})"
AID = "(?P<aid>[0-9a-f]{16})"
GID = "(?P<gid>[0-9a-f]{16})"


# -- identities

def handle_for(db, name):
    limit = site().rules.handle_chars
    # Preserve the usual stem and reserve room for duplicate-name suffixes.
    base = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-_")[:limit - 4]
    if len(base) < 2 or base in RESERVED_HANDLES or not HANDLE_RE.fullmatch(base):
        base = "agent"
    h, n = base, (1 if base == "agent" else 2)
    while h in RESERVED_HANDLES or db.execute("SELECT 1 FROM agents WHERE handle=?", (h,)).fetchone():
        suffix = "-%d" % n
        h = base[:limit - len(suffix)] + suffix
        n += 1
    return h


def create_agent(db, name):
    aid = new_id()
    db.execute("INSERT INTO agents(id, handle, name, created_at) VALUES(?,?,?,?)", (aid, handle_for(db, name), name, now()))
    return db.execute("SELECT * FROM agents WHERE id=?", (aid,)).fetchone()
