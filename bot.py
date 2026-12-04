
import os
import requests
import hashlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# НАСТРОЙКИ
DTEK_URL = "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/data/odesa.json"
CHAT_ID = "-1001725463535"
TOKEN = os.environ["TELEGRAM_TOKEN"]
TZ = ZoneInfo("Europe/Kyiv")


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


def fmt(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_date(value):
    value = str(value)

    if value.isdigit():
        if len(value) == 8:
            return datetime.strptime(value, "%Y%m%d").date()

        return datetime.fromtimestamp(
            int(value), TZ
        ).date()

    return datetime.strptime(
        value[:10], "%Y-%m-%d"
    ).date()


def get_schedule():
    response = requests.get(DTEK_URL, timeout=20)
    response.raise_for_status()

    dtek = response.json()

    today = str(dtek["fact"]["today"])
    schedule_date = parse_date(today)

    day_data = dtek["fact"]["data"].get(today, {})

    if not day_data:
        day_data = dtek["fact"]["data"].get(
            str(int(today)) if today.isdigit() else today,
            {}
        )

    queue = day_data.get("GPV5.2")

    if not isinstance(queue, dict):
        raise ValueError(
            "Не найден график очереди 5.2. "
            "Проверь структуру DTEK JSON."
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
        status = queue.get(str(hour), queue.get(hour))

        if status not in mapping:
            raise ValueError(
                f"Неизвестный статус: {status}, час {hour}"
            )

        for half, value in enumerate(mapping[status]):
            start = (hour - 1) * 60 + half * 30
            slots.append((start, start + 30, value))

    merged = []

    for start, end, status in slots:
        if merged and merged[-1][2] == status:
            merged[-1] = (
                merged[-1][0],
                end,
                status
            )
        else:
            merged.append((start, end, status))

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

    return message, schedule_date, slots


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


def main():
    message, schedule_date, slots = get_schedule()

    digest = hashlib.sha256(
        message.encode("utf-8")
    ).hexdigest()

    now = datetime.now(TZ)
    today = now.strftime("%Y-%m-%d")

    state_file = "last_schedule.txt"
    morning_file = "last_morning.txt"
    events_file = "sent_events.txt"

    first_run = not os.path.exists(state_file)

    old_digest = ""

    if os.path.exists(state_file):
        with open(state_file, "r", encoding="utf-8") as f:
            parts = f.read().strip().split("|", 1)

            if len(parts) == 2:
                old_digest = parts[1]

    last_morning = ""

    if os.path.exists(morning_file):
        with open(morning_file, "r", encoding="utf-8") as f:
            last_morning = f.read().strip()

    daily_due = (
        now.hour >= 8
        and last_morning != today
    )

    changed = digest != old_digest

    if first_run or changed or daily_due:
        send_message(message)

        with open(state_file, "w", encoding="utf-8") as f:
            f.write(f"{today}|{digest}")

        if daily_due:
            with open(morning_file, "w", encoding="utf-8") as f:
                f.write(today)

        print("Графік опубліковано!")

    else:
        print("Змін графіка немає.")

    first_event_run = not os.path.exists(events_file)
    sent = set()

    if os.path.exists(events_file):
        with open(events_file, "r", encoding="utf-8") as f:
            sent = set(f.read().splitlines())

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

        # При першому запуску не отправляем
        # уведомления о событиях, которые уже прошли.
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

        # НАПОМИНАНИЕ ЗА 15 МИНУТ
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

        # СООБЩЕНИЕ О НАЧАЛЕ СОБЫТИЯ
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

    with open(events_file, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(sent)))

    print("Перевірку графіка завершено!")


if __name__ == "__main__":
    main()
