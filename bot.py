
import os
import requests
import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

DTEK_URL = "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/main/data/odesa.json"
CHAT_ID = "-1001725463535"
TOKEN = os.environ["TELEGRAM_TOKEN"]
TZ = ZoneInfo("Europe/Kyiv")

def get_schedule():
    r = requests.get(DTEK_URL, timeout=20)
    r.raise_for_status()
    dtek = r.json()

    today = str(dtek["fact"]["today"])
    day_data = dtek["fact"]["data"].get(today, {})
    queue = day_data.get("GPV5.2")

    if not isinstance(queue, dict):
        raise ValueError("Не найден график очереди 5.2")

    if today.isdigit():
        date_text = datetime.fromtimestamp(
            int(today), TZ
        ).strftime("%d.%m.%Y")
    else:
        date_text = today

    intervals = []

    for hour in range(1, 25):
        status = queue.get(str(hour), queue.get(hour))

        mapping = {
            "yes": ["yes", "yes"],
            "no": ["no", "no"],
            "first": ["no", "yes"],
            "second": ["yes", "no"]
        }

        if status not in mapping:
            raise ValueError(f"Неизвестный статус: {status}, час {hour}")

        for half, value in enumerate(mapping[status]):
            start = (hour - 1) * 60 + half * 30
            intervals.append((start, start + 30, value))

    merged = []
    for start, end, status in intervals:
        if merged and merged[-1][2] == status:
            merged[-1] = (merged[-1][0], end, status)
        else:
            merged.append((start, end, status))

    def fmt(minutes):
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    lines = []
    for start, end, status in merged:
        if status == "yes":
            lines.append(f"🟢 {fmt(start)}–{fmt(end)} | Світло є")
        else:
            lines.append(f"🔴 {fmt(start)}–{fmt(end)} | Світла немає")

    message = (
        "🔌 ГРАФІК ВІДКЛЮЧЕНЬ — ПЛАХТІЇВКА\n"
        f"📅 Дата: {date_text}\n"
        "⚡ Черга: 5.2\n\n"
        + "\n".join(lines)
        + "\n\nℹ️ Графік може змінюватися протягом дня."
    )

    return message

def main():
    message = get_schedule()
    digest = hashlib.sha256(message.encode()).hexdigest()

    state_file = "last_schedule.txt"

    old_digest = ""
    if os.path.exists(state_file):
        with open(state_file, "r") as f:
            old_digest = f.read().strip()

    now = datetime.now(TZ)
    is_morning = now.hour == 8

    if digest == old_digest and not is_morning:
        print("Графік не змінився. Публікація не потрібна.")
        return

    response = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    response.raise_for_status()

    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(result)

    with open(state_file, "w") as f:
        f.write(digest)

    print("Графік успішно опубліковано!")

if __name__ == "__main__":
    main()
