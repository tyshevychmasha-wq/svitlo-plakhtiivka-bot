
import os
import requests
import hashlib

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


# =========================
# НАЛАШТУВАННЯ
# =========================

DTEK_URL = (
    "https://raw.githubusercontent.com/"
    "uapowerguardkit/outage-data-ua/main/data/odesa.json"
)

CHAT_ID = "-1001725463535"
TOKEN = os.environ["TELEGRAM_TOKEN"]
TZ = ZoneInfo("Europe/Kyiv")

STATE_FILE = "last_schedule.txt"
MORNING_FILE = "last_morning.txt"
EVENTS_FILE = "sent_events.txt"


# =========================
# ПОМИЛКИ ДЖЕРЕЛА
# =========================

class InvalidScheduleError(Exception):
    """Джерело не містить актуального планового графіка."""


def flag_is_true(value):
    if value is True:
        return True

    if isinstance(value, str):
        return value.strip().lower() in (
            "true", "1", "yes", "так"
        )

    return False


def contains_emergency_warning(value):
    """
    Перевіряє текст попередження від джерела.
    Під час аварійного режиму плановий графік не публікуємо.
    """

    if isinstance(value, dict):
        return any(
            contains_emergency_warning(item)
            for item in value.values()
        )

    if isinstance(value, list):
        return any(
            contains_emergency_warning(item)
            for item in value
        )

    if not isinstance(value, str):
        return False

    text = value.lower()

    warning_phrases = (
        "екстрен",
        "аварійн",
        "плановий графік не діє",
        "графік не діє",
    )

    return any(
        phrase in text
        for phrase in warning_phrases
    )


def validate_source(data, today):
    """
    Якщо джерело аварійне, резервне або застаріле,
    бот просто пропускає цю перевірку.
    Жодних повідомлень у Telegram не надсилає.
    """

    if not isinstance(data, dict):
        raise InvalidScheduleError("Некоректний JSON")

    meta = data.get("meta")

    if not isinstance(meta, dict):
        raise InvalidScheduleError("Відсутні метадані")

    if flag_is_true(meta.get("fallback")):
        raise InvalidScheduleError("Резервні дані")

    if flag_is_true(meta.get("emergency")):
        raise InvalidScheduleError("Аварійний режим")

    if contains_emergency_warning(data.get("attention")):
        raise InvalidScheduleError("Аварійне попередження")

    fact = data.get("fact")

    if not isinstance(fact, dict):
        raise InvalidScheduleError("Відсутні дані графіка")

    if contains_emergency_warning(fact):
        raise InvalidScheduleError("Аварійне повідомлення")

    source_today = fact.get("today")

    if source_today is None:
        raise InvalidScheduleError("Відсутня дата графіка")

    schedule_date = parse_date(source_today)

    if schedule_date != today:
        raise InvalidScheduleError("Застаріла дата графіка")

    return schedule_date


# =========================
# TELEGRAM
# =========================

def send_message(message):
    response = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(result)


# =========================
# ДАТА І ЧАС
# =========================

def fmt(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_date(value):
    value = str(value)

    if value.isdigit():
        if len(value) == 8:
            return datetime.strptime(
                value, "%Y%m%d"
            ).date()

        return datetime.fromtimestamp(
            int(value), TZ
        ).date()

    return datetime.strptime(
        value[:10], "%Y-%m-%d"
    ).date()


# =========================
# ОТРИМАННЯ ГРАФІКА
# =========================

def get_schedule():
    response = requests.get(
        DTEK_URL,
        timeout=20
    )

    response.raise_for_status()

    dtek = response.json()

    now = datetime.now(TZ)

    schedule_date = validate_source(
        dtek,
        now.date()
    )

    today_key = str(dtek["fact"]["today"])

    day_data = dtek["fact"]["data"].get(
        today_key,
        {}
    )

    queue = day_data.get("GPV5.2")

    if not isinstance(queue, dict):
        raise InvalidScheduleError(
            "Не знайдено графік черги 5.2"
        )

    date_text = schedule_date.strftime("%d.%m.%Y")

    mapping = {
        "yes": ["yes", "yes"],
        "no": ["no", "no"],
        "first": ["no", "yes"],
        "second": ["yes", "no"]
    }

    slots = []

    for hour in range(1, 25):
        status = queue.get(
            str(hour),
            queue.get(hour)
        )

        if status not in mapping:
            raise InvalidScheduleError(
                f"Невідомий статус: {status}, година {hour}"
            )

        for half, value in enumerate(mapping[status]):
            start = (hour - 1) * 60 + half * 30

            slots.append((
                start,
                start + 30,
                value
            ))

    # Об'єднуємо сусідні однакові проміжки
    merged = []

    for start, end, status in slots:
        if merged and merged[-1][2] == status:
            merged[-1] = (
                merged[-1][0],
                end,
                status
            )
        else:
            merged.append((
                start,
                end,
                status
            ))

    lines = []

    for start, end, status in merged:
        if status == "yes":
            lines.append(
                f"🟢 {fmt(start)}–{fmt(end)} — світло є"
            )
        else:
            lines.append(
                f"🔴 {fmt(start)}–{fmt(end)} — світла немає"
            )

    message = (
        "🔌 Графік світла — Плахтіївка\n"
        f"📅 {date_text}\n"
        "⚡ Черга 5.2\n\n"
        + "\n".join(lines)
        + "\n\n"
        "ℹ️ Графік може змінюватися протягом дня."
    )

    # Хешуємо саме проміжки графіка,
    # а не текст із датою.
    digest = hashlib.sha256(
        str(slots).encode("utf-8")
    ).hexdigest()

    return message, schedule_date, slots, digest


# =========================
# ПОДІЇ ВІДКЛЮЧЕННЯ
# =========================

def get_events(slots):
    events = []

    for i in range(1, len(slots)):
        start, _, status = slots[i]
        previous_status = slots[i - 1][2]

        if status == previous_status:
            continue

        kind = "off" if status == "no" else "on"

        events.append({
            "minute": start,
            "kind": kind
        })

    for i, event in enumerate(events):
        event["next_minute"] = (
            events[i + 1]["minute"]
            if i + 1 < len(events)
            else None
        )

    return events


# =========================
# СТАН БОТА
# =========================

def read_schedule_state():
    if not os.path.exists(STATE_FILE):
        return "", ""

    with open(
        STATE_FILE,
        "r",
        encoding="utf-8"
    ) as f:
        parts = f.read().strip().split("|", 1)

    if len(parts) != 2:
        return "", ""

    return parts[0], parts[1]


def save_schedule_state(today, digest):
    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as f:
        f.write(f"{today}|{digest}")


def read_morning_state():
    if not os.path.exists(MORNING_FILE):
        return ""

    with open(
        MORNING_FILE,
        "r",
        encoding="utf-8"
    ) as f:
        return f.read().strip()


def save_morning_state(today):
    with open(
        MORNING_FILE,
        "w",
        encoding="utf-8"
    ) as f:
        f.write(today)


def read_sent_events():
    if not os.path.exists(EVENTS_FILE):
        return set()

    with open(
        EVENTS_FILE,
        "r",
        encoding="utf-8"
    ) as f:
        return set(f.read().splitlines())


def save_sent_events(sent):
    with open(
        EVENTS_FILE,
        "w",
        encoding="utf-8"
    ) as f:
        f.write("\n".join(sorted(sent)))


# =========================
# ОСНОВНА РОБОТА БОТА
# =========================

def main():
    now = datetime.now(TZ)
    today = now.strftime("%Y-%m-%d")

    # Якщо джерело недоступне, аварійне,
    # резервне або має стару дату —
    # просто завершуємо перевірку.
    try:
        message, schedule_date, slots, digest = get_schedule()

    except (
        InvalidScheduleError,
        requests.RequestException,
        ValueError,
        KeyError,
        TypeError
    ) as error:
        print(
            f"Графік поки недоступний. "
            f"Telegram не повідомляємо. Причина: {error}"
        )
        return

    # =========================
    # ПУБЛІКАЦІЯ ГРАФІКА
    # =========================

    old_date, old_digest = read_schedule_state()

    last_morning = read_morning_state()

    first_run = not os.path.exists(STATE_FILE)

    daily_due = (
        now.hour >= 8
        and last_morning != today
    )

    # Зміною вважаємо лише зміну графіка
    # в межах тієї самої дати.
    changed = (
        old_date == today
        and digest != old_digest
    )

    # Перший запуск, ранкова публікація
    # або реальна зміна графіка.
    if first_run or daily_due or changed:
        send_message(message)

        save_schedule_state(today, digest)

        if daily_due:
            save_morning_state(today)

        print("Графік опубліковано!")

    else:
        print("Змін графіка немає.")

    # =========================
    # ПОПЕРЕДЖЕННЯ ТА ПОДІЇ
    # =========================

    first_event_run = not os.path.exists(EVENTS_FILE)

    sent = read_sent_events()

    events = get_events(slots)

    for event in events:
        minute = event["minute"]
        kind = event["kind"]
        next_minute = event["next_minute"]

        event_time = datetime.combine(
            schedule_date,
            datetime.min.time(),
            tzinfo=TZ
        ) + timedelta(minutes=minute)

        event_id = (
            f"{schedule_date}|{kind}|{fmt(minute)}"
        )

        warning_id = event_id + "|warning"

        if event_id in sent:
            continue

        # Під час першого запуску не надсилаємо
        # сповіщення про події, які вже минули.
        if first_event_run and now >= event_time:
            sent.add(event_id)
            sent.add(warning_id)
            continue

        next_time = (
            fmt(next_minute)
            if next_minute is not None
            else "час уточнюється"
        )

        warning_time = event_time - timedelta(minutes=15)

        # ПОПЕРЕДЖЕННЯ ЗА 15 ХВИЛИН
        if (
            warning_time <= now < event_time
            and warning_id not in sent
        ):
            if kind == "off":
                text = (
                    "⚠️ Невелике нагадування\n\n"
                    f"Через 15 хвилин, о {fmt(minute)}, "
                    "за графіком має зникнути світло.\n"
                    f"💡 Орієнтовно світло буде о {next_time}."
                )
            else:
                text = (
                    "💡 Невелике нагадування\n\n"
                    f"Через 15 хвилин, о {fmt(minute)}, "
                    "за графіком має з'явитися світло."
                )

            send_message(text)
            sent.add(warning_id)

        # ПОВІДОМЛЕННЯ ПРО ПОЧАТОК ПОДІЇ
        if now >= event_time:
            if kind == "off":
                text = (
                    "🔴 Світло за графіком вимкнули\n\n"
                    f"🕒 Час початку — {fmt(minute)}\n"
                    f"💡 Орієнтовно світло буде о {next_time}."
                )
            else:
                text = (
                    "🟢 Світло за графіком має з'явитися\n\n"
                    f"🕒 Час включення — {fmt(minute)}\n"
                    f"🔴 Наступне відключення — {next_time}."
                )

            send_message(text)
            sent.add(event_id)

            print(f"Подія відправлена: {event_id}")

    save_sent_events(sent)

    print("Перевірку графіка завершено!")


if __name__ == "__main__":
    main()
