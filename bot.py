
import os
import requests
import hashlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


# ==================================================
# НАСТРОЙКИ
# ==================================================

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

REQUEST_TIMEOUT = 25


# ==================================================
# ОШИБКИ ИСТОЧНИКА
# ==================================================

class InvalidScheduleError(Exception):
    pass


# ==================================================
# TELEGRAM
# ==================================================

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


# ==================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ==================================================

def fmt(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_date(value):
    value = str(value).strip()

    if not value:
        raise ValueError("Пустая дата")

    if value.isdigit():

        if len(value) == 8:
            return datetime.strptime(
                value, "%Y%m%d"
            ).date()

        if len(value) == 10:
            return datetime.fromtimestamp(
                int(value), TZ
            ).date()

    try:
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).date()

    except ValueError:
        raise ValueError(
            f"Неизвестный формат даты: {value}"
        )


def flag_is_true(value):
    if value is True:
        return True

    if isinstance(value, (int, float)):
        return value != 0

    if isinstance(value, str):
        return value.strip().lower() in (
            "true",
            "1",
            "yes",
            "да"
        )

    return False


def find_warning_text(data):
    """
    Ищем явные предупреждения об аварийном
    режиме и недействительности планового графика.
    """

    phrases = (
        "екстрен",
        "аварійн",
        "аварийн",
        "плановий графік не діє",
        "плановый график не действует",
        "графік не діє",
        "график не действует"
    )

    found = []

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                walk(item)

        elif isinstance(value, list):
            for item in value:
                walk(item)

        elif isinstance(value, str):
            text = value.lower()

            if any(p in text for p in phrases):
                if value not in found:
                    found.append(value)

    walk(data.get("meta", {}))
    walk(data.get("fact", {}))

    return found


def get_day_data(data, today_key, schedule_date):
    day_data = data.get("fact", {}).get("data", {})

    if not isinstance(day_data, dict):
        raise InvalidScheduleError(
            "В источнике отсутствуют данные графика."
        )

    possible_keys = [
        today_key,
        str(schedule_date),
        schedule_date.strftime("%Y%m%d"),
        schedule_date.strftime("%Y-%m-%d")
    ]

    for key in possible_keys:
        if key in day_data:
            return day_data[key]

    raise InvalidScheduleError(
        "В источнике нет графика на указанную дату."
    )


# ==================================================
# ПРОВЕРКА ДОСТОВЕРНОСТИ ИСТОЧНИКА
# ==================================================

def validate_source(data):

    if not isinstance(data, dict):
        raise InvalidScheduleError(
            "Источник вернул некорректный JSON."
        )

    now = datetime.now(TZ)
    today = now.date()

    fact = data.get("fact", {})
    meta = data.get("meta", {})

    if not isinstance(fact, dict):
        raise InvalidScheduleError(
            "Отсутствует раздел fact."
        )

    if not isinstance(meta, dict):
        raise InvalidScheduleError(
            "Некорректный раздел meta."
        )

    reasons = []

    # Проверка резервных данных

    if flag_is_true(meta.get("fallback")):
        reasons.append(
            "Источник использует резервные данные (fallback)."
        )

    # Проверка аварийного режима

    if flag_is_true(meta.get("emergency")):
        reasons.append(
            "Действует аварийный режим отключений."
        )

    # Проверка предупреждений источника

    warnings = find_warning_text(data)

    for warning in warnings:
        reasons.append(warning)

    # Проверка даты

    today_key = fact.get("today")

    if today_key is None:
        reasons.append(
            "Источник не указал дату графика."
        )
        schedule_date = None

    else:
        try:
            schedule_date = parse_date(today_key)

            if schedule_date != today:
                reasons.append(
                    "Дата графика не совпадает "
                    "с сегодняшней датой в Киеве."
                )

        except (ValueError, TypeError, OverflowError):
            schedule_date = None

            reasons.append(
                "Источник передал некорректную дату."
            )

    if reasons:
        raise InvalidScheduleError(
            "\n".join("• " + r for r in reasons)
        )

    return today_key, schedule_date


# ==================================================
# ПОЛУЧЕНИЕ ГРАФИКА
# ==================================================

def get_schedule():

    response = requests.get(
        DTEK_URL,
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    data = response.json()

    today_key, schedule_date = validate_source(data)

    day_data = get_day_data(
        data,
        today_key,
        schedule_date
    )

    if not isinstance(day_data, dict):
        raise InvalidScheduleError(
            "Некорректная структура данных дня."
        )

    queue = day_data.get("GPV5.2")

    if not isinstance(queue, dict):
        raise InvalidScheduleError(
            "Не найден график очереди GPV5.2."
        )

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

        if not isinstance(status, str):
            raise InvalidScheduleError(
                f"Нет корректного статуса для часа {hour}."
            )

        status = status.lower().strip()

        if status not in mapping:
            raise InvalidScheduleError(
                f"Неизвестный статус {status} "
                f"для часа {hour}."
            )

        for half, value in enumerate(mapping[status]):

            start = (
                (hour - 1) * 60
                + half * 30
            )

            slots.append((
                start,
                start + 30,
                value
            ))

    # Объединяем соседние одинаковые интервалы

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

    date_text = schedule_date.strftime("%d.%m.%Y")

    message = (
        "🔌 Графік світла — Плахтіївка\n"
        f"📅 {date_text}\n"
        "⚡ Черга 5.2\n\n"
        + "\n".join(lines)
        + "\n\n"
        "ℹ️ Графік може змінюватися протягом дня."
    )

    return message, schedule_date, slots


# ==================================================
# СОБЫТИЯ ВКЛЮЧЕНИЯ И ОТКЛЮЧЕНИЯ
# ==================================================

def get_events(slots):

    events = []

    for i in range(1, len(slots)):

        start, _, status = slots[i]

        previous_status = slots[i - 1][2]

        if status == previous_status:
            continue

        kind = (
            "off"
            if status == "no"
            else "on"
        )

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


# ==================================================
# ЧТЕНИЕ СОСТОЯНИЯ
# ==================================================

def read_schedule_state():

    if not os.path.exists(STATE_FILE):
        return "", "", ""

    with open(
        STATE_FILE,
        "r",
        encoding="utf-8"
    ) as f:

        parts = f.read().strip().split("|")

    state_date = parts[0] if len(parts) > 0 else ""
    digest = parts[1] if len(parts) > 1 else ""
    status = parts[2] if len(parts) > 2 else "VALID"

    return state_date, digest, status


def save_schedule_state(date, digest, status="VALID"):

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as f:

        f.write(
            f"{date}|{digest}|{status}"
        )


# ==================================================
# НЕДОСТОВЕРНЫЙ ГРАФИК
# ==================================================

def handle_invalid_schedule(reason):

    state_date, old_digest, old_status = (
        read_schedule_state()
    )

    # Не отправляем одинаковые предупреждения
    # каждые пять минут.

    if old_status == "INVALID":
        print(
            "Источник всё ещё передаёт "
            "недостоверные данные. Повтор не отправляем."
        )
        return

    now = datetime.now(TZ)

    message = (
        "⚠️ Увага! Наразі неможливо підтвердити "
        "актуальність графіка світла.\n\n"
        "Плановий графік тимчасово не публікуємо, "
        "щоб не вводити мешканців в оману.\n\n"
        f"Причина:\n{reason}\n\n"
        "🔄 Бот продовжує перевіряти джерело "
        "автоматично. Коли з'явиться актуальний "
        "графік, він буде опублікований."
    )

    send_message(message)

    save_schedule_state(
        state_date,
        old_digest,
        "INVALID"
    )

    print(
        f"Предупреждение об ошибке источника отправлено: "
        f"{now.isoformat()}"
    )


# ==================================================
# ОСНОВНАЯ ЛОГИКА
# ==================================================

def main():

    now = datetime.now(TZ)

    today = now.strftime("%Y-%m-%d")

    # Получаем и проверяем график

    try:

        message, schedule_date, slots = get_schedule()

    except InvalidScheduleError as error:

        handle_invalid_schedule(str(error))

        print(
            "Проверка остановлена: график недостоверен."
        )

        return

    except (
        requests.RequestException,
        ValueError,
        KeyError,
        TypeError
    ) as error:

        print(
            f"Ошибка получения данных: {error}"
        )

        # Не меняем состояние при временной
        # недоступности источника.

        return

    # Если график снова стал достоверным,
    # разрешаем новую публикацию.

    state_date, old_digest, old_status = (
        read_schedule_state()
    )

    digest = hashlib.sha256(
        message.encode("utf-8")
    ).hexdigest()

    first_run = not os.path.exists(STATE_FILE)

    changed = (
        digest != old_digest
        or state_date != today
        or old_status == "INVALID"
    )

    # Утренняя публикация

    last_morning = ""

    if os.path.exists(MORNING_FILE):

        with open(
            MORNING_FILE,
            "r",
            encoding="utf-8"
        ) as f:

            last_morning = f.read().strip()

    daily_due = (
        now.hour >= 8
        and last_morning != today
    )

    # Публикуем график

    if first_run or changed or daily_due:

        send_message(message)

        save_schedule_state(
            today,
            digest,
            "VALID"
        )

        if daily_due:

            with open(
                MORNING_FILE,
                "w",
                encoding="utf-8"
            ) as f:

                f.write(today)

        print("График успешно опубликован!")

    else:

        print("Изменений графика нет.")

    # ==================================================
    # УВЕДОМЛЕНИЯ О СОБЫТИЯХ
    # ==================================================

    first_event_run = not os.path.exists(EVENTS_FILE)

    sent = set()

    if os.path.exists(EVENTS_FILE):

        with open(
            EVENTS_FILE,
            "r",
            encoding="utf-8"
        ) as f:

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

        # При первом запуске не отправляем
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

        warning_time = (
            event_time - timedelta(minutes=15)
        )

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

            print(
                f"Подія відправлена: {event_id}"
            )

    # Сохраняем отправленные события

    with open(
        EVENTS_FILE,
        "w",
        encoding="utf-8"
    ) as f:

        f.write(
            "\n".join(sorted(sent))
        )

    print(
        "Проверка графика завершена!"
    )


# ==================================================
# ЗАПУСК
# ==================================================

if __name__ == "__main__":

    main()
