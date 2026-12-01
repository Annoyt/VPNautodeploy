#!/usr/bin/env python3
"""Move demo keys that would run out before the next monthly renewal to
the expiry the renewal gives now: 00:00 UTC on the 8th of next month
(bot/services/monthly_renewal.py, §74).

The renewal of 2026-12-01 still wrote "now + 30 days": the demo keys it
renewed run out on 2026-12-31 around 00:03 UTC, a day before the next
renewal, and the panel turns a key off at its expiry. A key granted on
the 1st of a 31-day month after the renewal ran out on the 31st the same
way, until grants got the same floor (DEMO_DAYS alone, before §74).

Runs inside the vpn-bot container:

    docker exec -w /app vpn-bot python3 scripts/demo_expiry.py           dry run
    docker exec -w /app vpn-bot python3 scripts/demo_expiry.py --apply   update

A key is moved when its holder has status 'demo' (whom the renewal
renews), and the panel's traffic row is on, under its quota and expires
before the target. The write changes the expiry and nothing else: the
counters, the quota, the flow and the on/off state stay as the panel
has them. A key the panel has turned off is left to the renewal, which
turns it back on. Each change is audited as
admin_actions('owner', 'demo_expiry', <chat_id>, '<old>-><new>').

Not on the 1st before 06:00 UTC: the renewal writes every key then, and
two writers of one key undo each other.
"""

import argparse
import os
import sys
from datetime import datetime, timezone

ACTION = 'demo_expiry'
# The renewal runs at 00:00 UTC on the 1st and takes minutes; the quota
# alerts wait 6 h for it (NotificationService.QUOTA_ALERT_HOLD_H).
RENEWAL_HOURS = 6


def stamp(ms) -> str:
    if not ms:
        return 'none'
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime(
        '%Y-%m-%d %H:%M UTC')


def demo_holders(db) -> list:
    """[(chat_id, email)]: status 'demo' with a key, as the renewal
    picks; by chat id."""
    return sorted((u.chat_id, u.email) for u in db.get_all_users() or []
                  if getattr(u, 'status', None) == 'demo' and u.email)


def why_not(row, target_ms):
    """None when the key is to be moved, else why it stays."""
    if row is None:
        return 'not on the panel'
    if not row.get('enable'):
        return 'off'
    total = int(row.get('total') or 0)
    if total and int(row.get('up') or 0) + int(row.get('down') or 0) >= total:
        return 'at its quota'
    expiry = int(row.get('expiryTime') or 0)
    if expiry <= 0:
        return 'no expiry'
    if expiry >= target_ms:
        return 'already later'
    return None


def plan(holders, rows, target_ms) -> list:
    """[(chat_id, email, expiry_ms, why)], why None = move it."""
    out = []
    for chat_id, email in holders:
        row = rows.get(email)
        expiry = int(row.get('expiryTime') or 0) if row else None
        out.append((chat_id, email, expiry, why_not(row, target_ms)))
    return out


def apply(db, xui, todo, target_ms) -> list:
    """Move every key of ``todo``, then read the panel once to see it.
    [(chat_id, ok)]."""
    written = []
    for chat_id, email, old in todo:
        if xui.sync_client_settings_sync(email, {'expiryTime': target_ms}):
            written.append((chat_id, email, old))
    rows = xui.client_rows_sync() or {}
    moved = set()
    for chat_id, email, old in written:
        row = rows.get(email) or {}
        if int(row.get('expiryTime') or 0) == target_ms:
            moved.add(chat_id)
            db.log_admin_action('owner', ACTION, chat_id,
                                f'{stamp(old)}->{stamp(target_ms)}')
    return [(chat_id, chat_id in moved) for chat_id, _e, _o in todo]


def main(argv=None, *, db=None, xui=None, now=None, out=sys.stdout) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--apply', action='store_true',
                    help='update (default: dry run)')
    args = ap.parse_args(argv)

    from bot.services import monthly_renewal
    now = monthly_renewal.as_utc(now or monthly_renewal.utc_now())
    if args.apply and now.day == 1 and now.hour < RENEWAL_HOURS:
        print(f'the monthly renewal runs until about '
              f'{RENEWAL_HOURS:02d}:00 UTC on the 1st; run this later',
              file=out)
        return 2

    if db is None or xui is None:
        import warnings
        warnings.simplefilter('ignore')
        from bot.config import Settings
        from bot.core.database import Database
        from bot.services.xui_service import XUIService
        config = Settings()
        db = db or Database(config.DB_PATH)
        xui = xui or XUIService(config)

    target_ms = monthly_renewal.demo_key_expiry_ms(now)
    rows = xui.client_rows_sync()
    if rows is None:
        print('the panel cannot be read; nothing changed', file=out)
        return 1
    rows_plan = plan(demo_holders(db), rows, target_ms)
    todo = [(c, e, x) for c, e, x, why in rows_plan if why is None]
    for chat_id, _email, expiry in todo:
        print(f'{chat_id}: {stamp(expiry)} -> {stamp(target_ms)}', file=out)
    left = {}
    for *_, why in rows_plan:
        if why:
            left[why] = left.get(why, 0) + 1
    kept = ', '.join(f'{why} {n}' for why, n in sorted(left.items()))
    summary = (f'{len(rows_plan)} demo keys, {len(todo)} to move to '
               f'{stamp(target_ms)}; left as they are: {kept or "none"}')
    if not args.apply:
        print(f'dry run: {summary}; --apply to update', file=out)
        return 0
    results = apply(db, xui, todo, target_ms)
    failed = [chat_id for chat_id, ok in results if not ok]
    # Not confirmed: the panel refused the write, or its row does not
    # show the new expiry. A second run moves what is still early.
    print(f'{summary}; moved {len(results) - len(failed)}, '
          f'not confirmed: {", ".join(failed) or "none"}', file=out)
    return 1 if failed else 0


if __name__ == '__main__':
    # Run as a file, sys.path starts at scripts/; the bot package is one
    # level up (/app in the container).
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
