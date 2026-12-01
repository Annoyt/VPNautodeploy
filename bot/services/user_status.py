"""What a key holder sees about their plan: the main menu's status line and
the traffic screen (AGENTS.md §72).

The panel is read on a worker thread and waited for at most
``PANEL_WAIT_S``: updates are handled one at a time, and the panel on exit
answers through the tunnel. Without an answer the menu shows the plan and
its date and leaves the traffic out.
"""

import logging
import threading
import time
from datetime import datetime
from typing import List, Optional

logger = logging.getLogger(__name__)

PANEL_WAIT_S = 3.0
PANEL_SKIP_AFTER_TIMEOUT_S = 60.0
_skip_until = 0.0  # time.monotonic()
GB = 1024 ** 3
MB = 1024 ** 2


def _en(lang) -> bool:
    return lang == 'en'


def human_size(n_bytes, lang) -> str:
    """2,1 ГБ / 2.1 GB; under a gigabyte in megabytes, never «0,0 ГБ»."""
    try:
        n = max(int(n_bytes or 0), 0)
    except (TypeError, ValueError):
        n = 0
    if n >= GB:
        value = f'{n / GB:.1f}'.rstrip('0').rstrip('.')
        if not _en(lang):
            value = value.replace('.', ',')
        return f"{value} {'GB' if _en(lang) else 'ГБ'}"
    return f"{round(n / MB)} {'MB' if _en(lang) else 'МБ'}"


def read_traffic(xui, email, timeout: Optional[float] = None) -> Optional[dict]:
    """The panel's counters for one key ({'upload', 'download', 'total'}),
    or None: no service, no email, an error, no answer within ``timeout``
    (``PANEL_WAIT_S`` by default), or anything that is not a dict. After a
    timeout the panel is skipped for ``PANEL_SKIP_AFTER_TIMEOUT_S``: menus
    come in bursts exactly when something upstream is down (the same rule
    as the failure report's panel read)."""
    global _skip_until
    if timeout is None:
        timeout = PANEL_WAIT_S
    if xui is None or not email:
        return None
    if time.monotonic() < _skip_until:
        return None
    box = {}

    def work():
        try:
            box['traffic'] = xui.get_client_traffic_sync(email)
        except Exception as e:     # the panel's own errors stay out of the menu
            logger.warning(f"user_status: traffic read failed: {e}")

    worker = threading.Thread(target=work, daemon=True, name='user-status-traffic')
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        _skip_until = time.monotonic() + PANEL_SKIP_AFTER_TIMEOUT_S
        logger.warning(f"user_status: no panel answer in {timeout:g} s, "
                       f"skipping it for {PANEL_SKIP_AFTER_TIMEOUT_S:g} s")
        return None
    traffic = box.get('traffic')
    return traffic if isinstance(traffic, dict) else None


def bot_xui(bot):
    """The bot's panel service, or None."""
    try:
        return bot.services.get('xui')
    except Exception:
        return None


def is_payer(user) -> bool:
    """A payer: status 'paid', or a payer's open ticket (told apart by the
    paid-until date or the paid previous state), as ``plan_header`` does."""
    status = getattr(user, 'status', '') or ''
    return status == 'paid' or (status == 'support_topic' and bool(
        getattr(user, 'subscription_expiry', None)
        or getattr(user, 'previous_state', None) == 'paid'))


def paid_until(user) -> Optional[datetime]:
    raw = getattr(user, 'subscription_expiry', None)
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except ValueError:
        return None
    return value.replace(tzinfo=None) if value.tzinfo else value


def lapsed(user, now: Optional[datetime] = None) -> bool:
    """A payer whose paid-until date has passed."""
    until = paid_until(user)
    return is_payer(user) and until is not None and until < (now or datetime.utcnow())


def _used_and_total(user, traffic) -> tuple:
    """(used bytes or None, total bytes or None, unlimited). The panel's
    total 0 is a key without a limit; without a panel answer the total is
    the user's quota_gb."""
    used = None
    total = None
    unlimited = False
    if traffic:
        used = int(traffic.get('upload', 0) or 0) + int(traffic.get('download', 0) or 0)
        if traffic.get('total') is not None:
            total = int(traffic.get('total') or 0) or None
            unlimited = total is None
    if total is None and not unlimited:
        try:
            quota = float(getattr(user, 'quota_gb', 0) or 0)
        except (TypeError, ValueError):
            quota = 0
        total = int(quota * GB) or None
    return used, total, unlimited


def next_demo_reset(now: datetime) -> datetime:
    """The demo allowance renews on the 1st at 00:00 (the scheduler's
    CronTrigger(day=1) for NotificationService._reset_demo_quota_sync)."""
    return datetime(now.year + (now.month == 12), now.month % 12 + 1, 1)


def menu_status_lines(user, traffic, lang, now: Optional[datetime] = None) -> List[str]:
    """The main menu's lines under «NekoVPN»: the plan, its date, the
    traffic when the panel answered, and the counting rule."""
    from bot.services.demo_tiers import vpn_only_note
    en = _en(lang)
    used, total, unlimited = _used_and_total(user, traffic)
    of = ''
    if used is not None and total:
        of = (f"{human_size(used, lang)} of {human_size(total, lang)}" if en else
              f"{human_size(used, lang)} из {human_size(total, lang)}")
    elif used is not None and unlimited:
        of = (f"{human_size(used, lang)}, no limit" if en else
              f"{human_size(used, lang)}, без ограничения")
    until = paid_until(user)
    day = until.strftime('%d.%m.%Y') if until else ''
    lines = []
    if is_payer(user):
        if lapsed(user, now):
            lines.append(f"⌛ Your subscription ended on {day}." if en else
                         f"⌛ Подписка закончилась {day}.")
            return lines
        head = (f"💎 Subscription until {day}" if en and day else
                "💎 Subscription" if en else
                f"💎 Подписка до {day}" if day else "💎 Подписка")
        lines.append(head + (f" · used {of}" if en and of else
                             f" · использовано {of}" if of else ''))
    elif of and unlimited:
        lines.append(f"🎁 Demo: used {of}" if en else f"🎁 Демо: использовано {of}")
    elif of:
        reset = next_demo_reset(now or datetime.utcnow())
        lines.append(f"🎁 Demo: {of} this month, renews on {reset:%d.%m}" if en else
                     f"🎁 Демо: {of} в этом месяце, обновится {reset:%d.%m}")
    elif total:
        lines.append(f"🎁 Demo: {human_size(total, lang)} a month" if en else
                     f"🎁 Демо: {human_size(total, lang)} в месяц")
    else:
        lines.append("🎁 Demo" if en else "🎁 Демо")
    ios = (getattr(user, 'platform', None) or '') == 'ios'
    lines.append(vpn_only_note('en' if en else 'ru', ios=ios))
    return lines


def stats_text(user, traffic, config, lang) -> str:
    """The traffic screen («📊 Статистика», /stats): used of total, down and
    up, and the counting rule. ``traffic`` is the panel's answer."""
    from bot.services.demo_tiers import demo_traffic_gb, stats_footer
    en = _en(lang)
    up = int(traffic.get('upload', 0) or 0)
    down = int(traffic.get('download', 0) or 0)
    used = up + down
    # The panel's own quota (0: no limit); the other-apps demo allowance
    # only when the panel's answer has no total at all.
    if traffic.get('total') is None:
        total = demo_traffic_gb(config, in_app=False) * GB
    else:
        total = int(traffic.get('total') or 0)
    if total:
        percent = round(used * 100 / total)
        amount = (f"{human_size(used, lang)} of {human_size(total, lang)} ({percent}%)" if en else
                  f"{human_size(used, lang)} из {human_size(total, lang)} ({percent}%)")
    else:
        amount = (f"{human_size(used, lang)}, no limit" if en else
                  f"{human_size(used, lang)}, без ограничения")
    if en:
        body = (f"📊 <b>Traffic</b>\n\n"
                f"Used: {amount}\n"
                f"⬇️ Received: {human_size(down, lang)} · ⬆️ Sent: {human_size(up, lang)}")
    else:
        body = (f"📊 <b>Трафик</b>\n\n"
                f"Использовано: {amount}\n"
                f"⬇️ Получено: {human_size(down, lang)} · ⬆️ Отправлено: {human_size(up, lang)}")
    return body + "\n\n" + stats_footer(user, config, total)
