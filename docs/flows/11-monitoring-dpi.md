# 11. Мониторинг и блокировки

Как сервис замечает, что протокол заблокирован или что-то легло, и что с этим делает. Запускают таймеры (пробы — 15 мин, тик тревог — 60 с, DPIMonitor — 10 мин, скрипт проверки на entry — 15 мин, репортёр на exit — 5 мин, сверка людей на exit — раз в минуту, отправка людей на DE — 5 мин, сводка DPI — 09:00 UTC) и клиенты со своей телеметрией.
Кончается тревогой в топике `TOPIC_AI` с ACK и разбором агента, понижением протокола в каскаде (`cascade_auto`), режимом lockdown или сообщением пользователям сети (обратный SOS).
Как понижение и lockdown меняют профиль пользователя — в [06-subscription-serving.md](06-subscription-serving.md).
Пейджер стоит на entry и говорит через бота. Молчит ли сам бот, смотрит сторож на DE — часть 9; как к сторожу попадает токен его бота — часть 10. Код обеих в репозитории с 2026-12-24; с того же дня сторож стоит на DE и ходит раз в минуту (§83).
Панель на exit при правке клиента теряет его из работающего Shadowsocks (stls); возвращает его сверка на exit — часть 11 (§87). Код в репозитории с 2026-12-24; на exit сверка ещё не стоит.
Пока exit лежит, stls уходит на DE (§71). Кого туда пускать, DE узнаёт от exit заранее: список людей приносит отправка — часть 12. Скрипты в репозитории с 2026-12-26; на серверах пока прежние, поставленные руками.

## Схема: часть 1 — пробы протоколов и пейджер

```mermaid
flowchart TD
    A1["Каждые 15 мин: прогон проб"] --> A2["Протоколы из настроек развёртывания"]
    A2 --> A3{"Сайдкар тега не готов?"}
    A3 -->|да| A4["Строк не пишем, только лог"]
    A3 -->|нет| A5["10 HEAD через сайдкар к exit"]
    A5 --> A6["Строки в outbound_health"]
    A6 --> A7["Загрузка 128 КБ в outbound_bulk"]
    A6 -.-> A8["Тик тревог: окно 3 прогонов"]
    A8 --> A9{"Новейшая строка старше 45 мин?"}
    A9 -->|да| A10["protocol_down:probe_pipeline, critical"]
    A9 -->|нет| A11["Вердикт окна каждого протокола"]
    A11 --> A12{"Выключен в каскаде?"}
    A12 -->|да| A13["Без тревоги, ключ закрывается молча"]
    A12 -->|нет| A14{"Все протоколы каскада тёмные?"}
    A14 -->|да| A15["protocol_down:all, critical"]
    A14 -->|нет| A16{"Вердикт протокола?"}
    A16 -->|dark| A17["protocol_down:‹tag›, critical"]
    A16 -->|degraded| A18["protocol_down:‹tag›:degraded, warn"]
    A16 -->|мало строк| A19["Нет вердикта: ключ ждёт"]
    A16 -->|ok| A20["Ключ здоров"]
    A10 --> A21["Доставка и ACK: часть 2"]
    A13 --> A21
    A15 --> A21
    A17 --> A22{"Понижен для всех или warn?"}
    A18 --> A22
    A22 -->|да| A23["Одно сообщение на инцидент"]
    A22 -->|нет| A21
    A23 --> A21
    A19 --> A21
    A20 --> A21
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class A1 timer
    class A5 ext
```

## Схема: часть 2 — доставка тревоги, ACK и разбор агента

```mermaid
flowchart TD
    B1["Каждые 60 с: тик тревог"] --> B2["Все проверки по очереди"]
    B2 --> B3{"Ключ в ответе проверки?"}
    B3 -->|нет| B4{"Проверка вынесла вердикт?"}
    B4 -->|нет| B5["Ключ не меняется"]
    B4 -->|да| B6{"Открыт и 5 тихих тиков?"}
    B6 -->|да| B7["Закрыт, «✅ Восстановилось» в топик, у выключенного молча"]
    B6 -->|нет| B9["Ждём следующего тика"]
    B3 -->|да| B8{"Серия набрана, нет ACK и паузы?"}
    B8 -->|нет| B9
    B8 -->|да| B10["Строка в alert_history"]
    B10 --> B11{"critical и не dpi_*?"}
    B11 -->|нет| B12["Только дашборд «Алерты»"]
    B11 -->|да| B13["Топик TOPIC_AI, кнопка «✅ Понятно»"]
    B13 --> B14["ACK: тишина 6 ч"]
    B10 --> B15{"Чей разбор?"}
    B15 -->|protocol_down, inbound_drop| B16["Один ход агента на тик"]
    B15 -->|dpi_hsfail, dpi_short, dpi_rst| B17["DPI: разбор только в дашборд"]
    B15 -->|прочие| B18["Без агента"]
    B16 --> B19["Hermes: сначала protocol_healthcheck.py"]
    B19 --> B20{"Агент ответил?"}
    B20 -->|нет| B21["«🤖 Агент не ответил» в топик"]
    B20 -->|да| B22["Диагноз в alert_history и топик"]
    B22 --> B23["Кнопка ▶️, если есть ДЕЙСТВИЕ"]
    B23 --> B24["Админ жмёт: restart_xray или demote 6 ч"]
    B21 --> B25["/protocols: сводка без агента"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class B1 timer
    class B13,B19 ext
```

## Схема: часть 3 — скрипт проверки на entry и путь к exit

```mermaid
flowchart TD
    C1["Каждые 15 мин на entry: protocol_healthcheck.py"] --> C2["Слои: bot.db, entry, exit по ssh"]
    C2 --> C3["Туннели exit → entry: файлы, очереди"]
    C3 --> C4["Вердикт протоколов и находки"]
    C2 --> C25["Сертификаты: адрес подписок, hysteria, acme.sh"]
    C2 --> C26["Свежая сессия hy2 через probe-proxy"]
    C2 --> C27["Журнал haproxy: подключения снаружи без данных"]
    C2 --> C34["Приём обычных клиентов: сервер говорит первым?"]
    C1 --> C28["Из РФ: пробы Globalping, если цели заданы"]
    C25 --> C4
    C26 --> C4
    C27 --> C4
    C34 --> C4
    C28 --> C4
    C4 --> C5["POST /api/healthcheck/report с токеном"]
    C5 --> C6{"Токен, размер, JSON в порядке?"}
    C6 -->|нет| C7["Отказ 403, 413 или 400"]
    C6 -->|да| C8["Отчёт в healthcheck_reports"]
    C8 -.-> C9["Тик тревог: 3 последних отчёта"]
    C9 --> C10{"Отчётов не было никогда?"}
    C10 -->|да| C11["Таймер не стоит: молчим"]
    C10 -->|нет| C12{"Новейший старше 45 мин?"}
    C12 -->|да| C13["healthcheck:stale, находки ждут"]
    C12 -->|нет| C14{"Слой слеп 3 прогона подряд?"}
    C14 -->|да| C15["healthcheck:blind, critical"]
    C14 -->|нет| C16["Находка → healthcheck:‹key›, без агента"]
    C15 --> C16
    C16 --> C17["entry_tunnel:* открыт: затор туннеля"]
    C18["Каждую минуту: путь к exit"] --> C19{"Цели заданы?"}
    C19 -->|нет| C20["Нечего смотреть, ключи лечатся"]
    C19 -->|да| C21["TCP, PROXY v2, TLS: exit и транзиты"]
    C21 --> C22["Последняя проверка для /protocols"]
    C22 --> C23["reach:exit или reach:via:‹имя›"]
    C23 --> C24["Раз на инцидент, потом «Восстановилось»"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class C1,C18 timer
    class C21 ext
```

## Схема: часть 4 — DPIMonitor и каскад

```mermaid
flowchart TD
    D1["Каждые 10 мин: DPIMonitor"] --> D2{"Монитор включён?"}
    D2 -->|нет| D3["Прогон пропущен, lockdown тоже"]
    D2 -->|да| D4["Пробы: dark, degraded, bulk"]
    D4 --> D5{"Деградация, но юзеры ходят как обычно?"}
    D5 -->|да| D6["Вето на degraded"]
    D5 -->|нет| D7["Клиенты: client_dark и client_dark_global"]
    D6 --> D7
    D7 --> D8["По ASN: Reality, шторм hy2, жалобы"]
    D8 --> D9{"Сборщик упал, пробы стары, туннель забит?"}
    D9 -->|да| D10["Правило заморожено: без вердикта"]
    D9 -->|нет| D11{"Состояние в app_settings читается?"}
    D10 --> D11
    D11 -->|нет| D3
    D11 -->|да| D12{"Все измеренные протоколы тёмные?"}
    D12 -->|да| D13["Ничего не двигаем, серии стоят"]
    D12 -->|нет| D14["Серии bad и good по правилам"]
    D14 --> D15{"Горит 2 оценки, 30 мин прошло?"}
    D15 -->|да| D16["Понизить: в конец каскада"]
    D15 -->|нет| D17{"Тихо 6·2ⁿ оценок, 30 мин прошло?"}
    D17 -->|да| D18["Вернуть на место"]
    D17 -->|нет| D19["cascade_auto и серии в app_settings"]
    D13 --> D19
    D16 --> D19
    D18 --> D19
    D19 -->|есть изменения| D20["Аудит и сообщение в TOPIC_AI"]
    D19 --> D21["/sub и карточка: понижённые в конце"]
    D19 -->|понижение client_dark| D22["client_dark: обратный SOS, часть 7"]
    D19 --> D23["Детектор lockdown, часть 5"]
    D20 --> D24["/cascade: обзор и отмена"]
    D24 -.->|reset| D19
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class D1 timer
    class D20 ext
```

## Схема: часть 5 — lockdown

```mermaid
flowchart TD
    E1["Детектор на пробах этого прогона"] --> E2{"lockdown_mode читается?"}
    E2 -->|нет| E3["Детектор пропущен"]
    E2 -->|да| E4{"Пробы свежие, сборщик цел?"}
    E4 -->|нет| E5["Серии заморожены, событий нет"]
    E4 -->|да| E6{"ws измерен и тёмен?"}
    E6 -->|да| E5
    E6 -->|нет| E7{"≥2 прямых измерены, все тёмные, ws жив?"}
    E7 -->|да| E8["streak_on +1, streak_off в ноль"]
    E7 -->|нет| E9{"≥2 прямых живы?"}
    E9 -->|нет| E5
    E9 -->|да| E10["streak_off +1, streak_on в ноль"]
    E8 --> E11{"auto, streak_on ≥ 2, не активен?"}
    E11 -->|да| E13["LOCKDOWN включён: auto:probe_signature"]
    E11 -->|нет| E12["Только серии: видно в /lockdown"]
    E10 --> E14{"auto, streak_off ≥ 12, включал детектор?"}
    E14 -->|да| E15["LOCKDOWN снят"]
    E14 -->|нет| E12
    E13 --> E16["lockdown_mode, аудит, сообщение в TOPIC_AI"]
    E15 --> E16
    E16 --> E17["/sub: ws первым, DNS через туннель"]
    E16 --> E18["Тик тревог: lockdown:active раз в 2 ч"]
    E18 -.-> E19["/lockdown on, off, auto"]
    E19 --> E17
```

## Схема: часть 6 — отчёты exit и тревоги DPI

```mermaid
flowchart TD
    F1["Каждые 5 мин на exit: репортёр"] --> F2["Новые строки логов xray, журнал hysteria"]
    F2 --> F3["Отказ REALITY: адрес юзера или чужой"]
    F3 --> F4["POST /api/dpi/exit_report по пину"]
    F4 --> F5{"Токен X-DPI-Token верен?"}
    F5 -->|нет: окно уйдёт снова| F1
    F5 -->|да| F6["Присутствие, сессии hy2, протоколы юзеров"]
    F6 --> F7["Гео-корзины в dpi_metrics"]
    F7 --> F8["Пульс в exit_reports, и пустой"]
    F9["Каждые 5 мин: hy2 и RST"] -.-> F10["Тик: сбои рукопожатий за час"]
    F7 -.-> F10
    F10 --> F11{"Чьи адреса у сбоев?"}
    F11 -->|наших юзеров| F12["dpi_hsfail_users: дашборд, без агента"]
    F11 -->|незнакомые или не разделены| F13["dpi_hsfail: дашборд и агент"]
    F12 --> F14{"Туннель exit → entry был забит?"}
    F13 --> F14
    F14 -->|да| F15["warn, пометка затора, без агента"]
    F7 -.-> F16["dpi_rst: только дашборд; dpi_short не срабатывает"]
    F9 -.-> F16
    F7 -.-> F17["Тик: подключения инбаундов по 2 ч"]
    F8 -.-> F17
    F9 -.-> F17
    F17 --> F26{"Выключен в каскаде?"}
    F26 -->|да| F27["Без тревоги, закрывается молча; часы в журнал"]
    F26 -->|нет| F18{"Отчёты были, протокол не понижен?"}
    F18 -->|нет| F28{"Открыт 18+ дней, а базы нет?"}
    F28 -->|да| F29["«⏹ Снято» с пометкой, база заново"]
    F28 -->|нет| F19["Без вердикта, ключ ждёт"]
    F18 -->|да| F20{"4 блока ниже 1/5 обычного?"}
    F20 -->|да| F21["inbound_drop:‹proto›, critical, агент"]
    F20 -->|нет| F22["Инбаунд в норме, ключ лечится"]
    F17 --> F23["Отчётов нет или пустые: warn"]
    F7 -.-> F24["09:00 UTC: сводка DPI в топик"]
    F24 --> F25["Разбор агента в dpi_reports"]
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class F1,F9,F24 timer
```

## Схема: часть 7 — телеметрия клиентов и обратный SOS

```mermaid
flowchart TD
    G1["Клиент Clash проверяет каждый протокол"] --> G2["GET /probe/‹token›/p-‹proto›: сразу 204"]
    G2 --> G3{"Токен и группа знакомы?"}
    G3 -->|нет| G4["Строки нет"]
    G3 -->|да| G5["client_probe: раз в минуту на группу"]
    G5 --> G6["Кто жив через каскад за 2 ч"]
    G6 --> G7{"В сети ≥3 мёртвых, 0 живых?"}
    G7 -->|да| G8["client_dark: понизить в этой сети"]
    G7 -->|нет| G11["Нет сигнала: тишина не сигнал"]
    G6 --> G9{"≥2 мёртвых в ≥2 сетях, 0 живых?"}
    G9 -->|да| G10["client_dark_global: понизить везде"]
    G9 -->|нет| G11
    G8 -.-> G12["Вернуть, когда клиент снова прошёл"]
    G10 -.-> G12
    G8 -->|понижение применено| G13["Обратный SOS после понижения client_dark"]
    G13 --> G14{"Лимит отправок читается?"}
    G14 -->|нет| G15["Никому не пишем"]
    G14 -->|да| G16["Сеть, активный ключ, p-‹proto› за сутки"]
    G16 --> G17{"Писали ему за 24 ч?"}
    G17 -->|да| G18["Пропуск: лимит раз в сутки"]
    G17 -->|нет| G19["Отметить в reverse_sos_sent заранее"]
    G19 --> G20["Telegram или письмо для ext_*"]
    G20 --> G21["Аудит и строка в TOPIC_AI"]
    G5 -.-> G22["Дашборд: клиенты по операторам"]
    G5 -.-> G23["Личное понижение на /sub, см. 06"]
    G5 -.-> G24["lockdown: ws первым, где проходит"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class G1,G20 ext
```

## Схема: часть 8 — диагностика сети из NekoVPN

```mermaid
flowchart TD
    H1["NekoVPN: drop при сбое, ok ежечасно"] --> H2["POST /api/neko/netstat, NekoToken"]
    H2 --> H3["Запрос не попадает в журналы"]
    H3 --> H4{"Метод POST?"}
    H4 -->|нет| H5["Отказ: 405, 401, 429, 413, 400"]
    H4 -->|да| H6{"Токен активного ключа?"}
    H6 -->|нет| H5
    H6 -->|да| H7{"Не больше 30 в час?"}
    H7 -->|нет| H5
    H7 -->|да| H8{"Тело ≤ 64 КБ и строго верно?"}
    H8 -->|нет| H5
    H8 -->|да| H9["netstat_events без токена и адреса"]
    H9 --> H10["204"]
    H9 -.-> H11["Раз в сутки: удалить старше 14 дней"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class H1 ext
    class H11 timer
```

## Схема: часть 9 — сторож бота на DE

```mermaid
flowchart TD
    W1["Каждую минуту на DE: сторож бота"] --> W2["GET /health бота по двум путям"]
    W2 --> W3["Путь exit: зеркало Cloudflare, Caddy, туннель exit"]
    W2 --> W4["Путь DE: свой туннель DE → entry, вход бота :8448"]
    W3 --> W5{"Сколько путей ответили?"}
    W4 --> W5
    W5 -->|ни один| W8["🔴 Ничего не отвечает"]
    W5 -->|один или оба| W18{"Бот пишет, что Telegram молчит 3+ мин?"}
    W18 -->|да| W19["🟠 Бот жив, но нем"]
    W18 -->|нет, ответили оба| W6["✅ Бот отвечает"]
    W18 -->|нет, ответил один| W7["🟡 Бот жив, один путь лежит"]
    W6 --> W9["Серия вердикта — в файл состояния"]
    W7 --> W9
    W8 --> W9
    W19 --> W9
    W9 --> W10{"Не то, что объявлено, и держится 2 прогона?"}
    W10 -->|нет| W11["Молчим до следующей минуты"]
    W10 -->|да| W16{"Токен и топик есть в файле на DE?"}
    W16 -->|нет| W17["Сказать нечем: строка в журнал"]
    W16 -->|да| W12["Сообщение в топик от бота-сторожа"]
    W12 --> W13{"Telegram принял?"}
    W13 -->|да| W14["Объявленный вердикт — в файл"]
    W13 -->|нет| W15["Объявленное прежнее, повтор через минуту"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class W1 timer
    class W3,W4,W12 ext
```

Чего сторож не видит:
- **Сторож сам лёг.** Если выключен DE или остановлен таймер, сторож молчит. О лежащем DE пишет бот (`protocol_down:de`, A17). Остановленный таймер видно только в дашборде: блок «Сторож бота» пишет, когда сторож последний раз приходил за настройками (X9). Тревоги об этом нет.
- **Авария, которая уносит и DE.** Если DE и exit лягут разом (один хостинг, одна сеть), молчат и бот, и сторож. Это довод за второго сторожа вне наших серверов (план G8).

## Схема: часть 10 — токен сторожа: из дашборда на DE

```mermaid
flowchart TD
    X1["Владелец: дашборд, Настройки → «Сторож бота»"] --> X2["Токен запечатан на странице; топик; отпечаток ключа"]
    X2 --> X3{"Другой бот, getMe и пробное сообщение прошли?"}
    X3 -->|нет| X4["Отказ с причиной, ничего не сохранено"]
    X3 -->|да| X5["Токен ждёт в памяти бота, до 15 мин"]
    X6["Сторож, каждый прогон: GET настроек по пути DE"] --> X7{"Ключ сторожа верен, запрос без прокси?"}
    X7 -->|нет| X8["Отказ: 404 или 403"]
    X7 -->|да| X9["Бот отмечает: сторож на связи"]
    X9 --> X10{"У бота версия новее, чем у сторожа?"}
    X5 -.-> X10
    X10 -->|нет| X11["Ответ без токена"]
    X10 -->|да| X12["Топик и ждущий токен — сторожу"]
    X12 --> X13["Сторож пишет файл настроек на DE"]
    X13 --> X14["Сторож называет новую версию: бот забывает токен"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class X1 ext
    class X6 timer
```

## Схема: часть 11 — потерянные люди Shadowsocks на exit

```mermaid
flowchart TD
    U1["Каждую минуту на exit: сверка людей"] --> U2["Кого пускает работающий xray, затем кто включён в панели"]
    U2 --> U3{"xray и база панели ответили?"}
    U3 -->|нет| U4["Ничего не трогаем"]
    U3 -->|да| U5{"Кого-то не хватает?"}
    U5 -->|нет| U6["Все на месте"]
    U5 -->|да| U7["Через 5 с ещё раз то же чтение"]
    U7 --> U8{"Не хватает тех же людей?"}
    U8 -->|нет| U6
    U8 -->|да| U9["Добавить их в работающий xray, без перезапуска"]
    U9 --> U10["Перечитать панель: кого за это время выключили или перевели на новый ключ — убрать"]
    U10 --> U11{"Все вернулись?"}
    U11 -->|да| U6
    U11 -->|нет| U12["Кто потерян и с какого времени"]
    U4 --> U13["Файл состояния: время, итог, потерянные"]
    U6 --> U13
    U12 --> U13
    U14["Каждые 15 мин: скрипт проверки (C2) сверяет xray с панелью сам"] --> U15{"Кого-то не хватает?"}
    U15 -->|нет| U16["Все на месте, находки нет"]
    U15 -->|да| U17{"Только в Shadowsocks, сверка живая, пропажа моложе 3 мин?"}
    U17 -->|"да, она их вернёт"| U16
    U17 -->|нет| U18["🔴 «xray на exit не пускает людей»"]
    U14 --> U19{"Сверка смотрела за последние 5 мин?"}
    U13 -.-> U19
    U19 -->|"да, или её не ставили"| U20["Находки нет"]
    U19 -->|нет| U21["🟠 «Сверка людей не работает»"]
    U18 --> U22["Тревога healthcheck:‹key› (C16)"]
    U21 --> U22
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class U1,U14 timer
    class U2,U7,U9,U10 ext
```

## Схема: часть 12 — список людей для запасного входа на DE

```mermaid
flowchart TD
    S1["Каждые 5 мин на exit: отправка людей на DE"] --> S2["Вход stls и кто на нём включён — из базы панели, только чтение"]
    S2 --> S3{"База прочиталась, вход включён, люди есть?"}
    S3 -->|нет| S4["Не отправлено: на DE остаётся прошлый список"]
    S3 -->|да| S5{"Ключ человека той длины, что нужна?"}
    S5 -->|нет| S6["Этого человека не шлём, только считаем"]
    S5 -->|да| S7["В список: метка вместо имени и ключ"]
    S7 --> S8["ssh на DE: адрес и ключ узла — из файла настроек"]
    S8 --> S9{"DE пустил?"}
    S9 -->|нет| S4
    S9 -->|да| S10{"DE проверяет весь список: всё верно?"}
    S10 -->|нет| S4
    S10 -->|да| S11["Настройки запасного входа: люди из списка, остальное — своё, адреса DE под запретом"]
    S11 --> S12{"Настройки изменились?"}
    S12 -->|нет| S13["Работающий вход не трогаем"]
    S12 -->|да| S14{"xray принимает новые?"}
    S14 -->|нет| S4
    S14 -->|да| S15["Заменить и перезапустить запасной вход"]
    S13 --> S16{"Запасной вход принимает соединения?"}
    S15 --> S16
    S16 -->|нет| S18["Файл состояния: когда DE последний раз принял список и почему не вышло"]
    S16 -->|да| S17["Список на DE: время и число людей"]
    S4 --> S18
    S17 --> S18
    S6 -.-> S18
    S19["Каждые 15 мин: скрипт проверки (C2) читает файл состояния"] --> S20{"DE принимал список за последние 3 ч?"}
    S18 -.-> S19
    S20 -->|"да, или отправку не ставили"| S21["Находки нет"]
    S20 -->|нет| S22["🔴 «Запасной вход на DE не получает список людей»"]
    S22 --> S23["Тревога healthcheck:‹key› (C16), одно сообщение на сбой"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class S1,S19 timer
    class S2,S8,S15 ext
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Джоба `health_check` раз в 15 мин запускает прогон проб по всем тегам (§48). | `bot/services/notifications.py` · `NotificationService._health_check_sync`; `bot/services/health_checker.py` · `HealthChecker.check_all_outbounds` |
| A2 | Теги из настроек: reality, hy2, ws, stls всегда; hy2t при `HY2T_PORT`; резерв `de` при `FALLBACK_NODE_HOST` и `FALLBACK_NODE_PBK`; xhr при `XHR_SNI`; ssh и ssh-entry там, где бот выдаёт SSH-путь. xhr, ssh, ssh-entry идут через сайдкар `probe-proxy-mihomo`, остальные — через `probe-proxy` (sing-box). | `bot/services/health_checker.py` · `HealthChecker.probe_tags_for`; `bot/services/health_checker.py` · `HealthChecker.probe_ports_for` |
| A3 | Только для de, xhr, ssh, ssh-entry: порт их сайдкара не принимает TCP за 3 с, или все 10 ответов `proxy_down` (вход для тега ещё не сгенерирован). | `bot/services/health_checker.py` · `HealthChecker._check_protocol`; `bot/services/health_checker.py` · `HealthChecker._sidecar_answers` |
| A4 | Ничего не пишется, в лог — предупреждение: «тёмные» строки пейджили бы путь, который может быть жив. | `bot/services/health_checker.py` · `HealthChecker._check_protocol` |
| A5 | Одновременно 10 HEAD к целям `PROBE_TARGETS` через HTTP-прокси сайдкара, у каждого свои 10 с. Статус ok (ответ ниже 400), blocked (403), error, timeout, proxy_down; задержка пишется, если ответ вернулся. У четырёх базовых тегов мёртвый сайдкар даёт строки без задержки — proxy_down (порт закрыт) или error (контейнера нет, имя не находится): все протоколы тёмные разом (A15). | `bot/services/health_checker.py` · `HealthChecker._check_one`; `bot/services/probe_rules.py` · `PROBE_TARGETS` |
| A6 | Строка на (протокол, цель) с временем. | `bot/services/health_checker.py` · `HealthChecker._write_result` |
| A7 | Загрузка 128 КБ с speed.cloudflare.com за 20 с: ok, partial (началась и встала), timeout, error, proxy_down; пишется в `outbound_bulk`, не в `outbound_health`. Её читают DPIMonitor (`probe_bulk`, D4) и /protocols. | `bot/services/health_checker.py` · `HealthChecker._check_bulk`; `bot/services/health_checker.py` · `HealthChecker._write_bulk` |
| A8 | Проверка в тике тревог (B2): строки за 3 ч, у каждого тега новейшие 30 (3 прогона по 10), и `cascade_protocol_order`. Ошибка чтения — ни одного вердикта. | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A9 | Новейшая строка таблицы старше 45 мин, или строк нет вовсе. | `bot/services/alert_manager.py` · `check_protocol_probe_down`; `bot/services/probe_rules.py` · `PROBE_STALE_MIN` |
| A10 | «Пробы не пишутся N мин», critical, после 2 тиков; ключи протоколов без вердикта. | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A11 | Меньше 15 строк — мало строк; ни одной живой (есть задержка или ok) — dark; от 25 строк и ok меньше 25 % — degraded; иначе ok. Те же числа у пейджера, DPIMonitor, /protocols и скрипта проверки. | `bot/services/probe_rules.py` · `judge_window`; `bot/services/probe_rules.py` · `is_alive` |
| A12 | Протокол выключен в редакторе каскада, или opt-in протокол (xhr) никто не включил. | `bot/services/probe_rules.py` · `operator_disabled` |
| A13 | Тревоги нет, ключи протокола проверены и закрываются молча, без «Восстановилось» (§78): ничего не восстановилось, его выключил оператор. Выключенный, но отвечающий протокол доказывает, что канал жив (A14 «нет»). | `bot/services/alert_manager.py` · `check_protocol_probe_down`; `bot/services/alert_manager.py` · `AlertManager._mark_healthy` |
| A14 | Не меньше 2 протоколов каскада с вердиктом, все dark, и ни один выключенный не отвечает. Резерв de, ssh и ssh-entry сюда не входят. | `bot/services/alert_manager.py` · `check_protocol_probe_down`; `bot/services/probe_rules.py` · `NON_CASCADE_TAGS` |
| A15 | «Все протоколы молчат (N шт.)», critical, после 2 тиков: сайдкар, линк entry→exit или сам exit. Ключи отдельных протоколов без вердикта. | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A16 | Вердикт окна каждого включённого протокола. | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A17 | «Протокол X мёртв (лежит …)», critical, после 2 тиков; de — «Резерв DE не отвечает», critical; ssh и ssh-entry — warn. В деталях каждой тревоги строка по всем протоколам. | `bot/services/alert_manager.py` · `check_protocol_probe_down`; `bot/services/probe_rules.py` · `summary_line` |
| A18 | «Протокол X деградировал: ok a/n», warn, после 3 тиков — по умолчанию только дашборд. | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A19 | Меньше 15 строк: ключ не проверен, открытая тревога остаётся как была. | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A20 | Ключ проверен и тревоги нет: тихий тик (B6). | `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| A21 | Проверка отдаёт тику тревоги и множество проверенных ключей. | `bot/services/alert_manager.py` · `AlertManager.run_once` |
| A22 | Протокол понижен для всех (`cascade_auto` или `cascade_manual` глобально, §49), или тревога warn: ssh, ssh-entry, любая `:degraded`. Понижения не прочитались — ответ «нет»: из-за них пейджер не замолкает (§78). | `bot/services/alert_manager.py` · `check_protocol_probe_down`; `bot/services/demotion_spans.py` · `global_demotions` |
| A23 | `repeat=False`: одно сообщение на инцидент, без повтора раз в 2 ч (B8), «Восстановилось» — как обычно. У пониженного в деталях — с какого времени и что убрать его у юзеров совсем — выключить в каскаде. 2026-11-19…12-04 ws (мёртв, понижен правилом probe_bulk) пейджил critical 177 раз, прямой SSH оставил 177 строк дашборда. | `bot/services/alert_manager.py` · `check_protocol_probe_down`; `bot/services/alert_manager.py` · `AlertManager._process_alert` |
| B1 | Джоба `alert_tick` раз в 60 с (если AlertManager собрался) — один проход `run_once`. Последний огонь, ACK и «открыт» каждого ключа лежат в `alert_state` и переживают рестарт; серии — только в памяти. | `bot/services/notifications.py` · `NotificationService._alert_tick_sync`; `bot/services/alert_manager.py` · `AlertManager.run_once`; `bot/services/alert_manager.py` · `AlertManager._load_state` |
| B2 | Проверки по порядку: Telegram API, CPU, RAM, диск, агент, sidecar перезагрузки xray, inbound'ы локальной панели, пробы (часть 1), инбаунды exit (часть 6), скрипт проверки (часть 3), DPI (часть 6), lockdown (часть 5), бэкап, путь к exit (часть 3). Ответ проверки — ничего, тревога или префикс со списком тревог (и множеством проверенных ключей). Упавшая проверка ничего не меняет. | `bot/services/alert_manager.py` · `build_default_checks`; `bot/services/alert_manager.py` · `check_telegram_api`; `bot/services/alert_manager.py` · `check_cpu`; `bot/services/alert_manager.py` · `check_ram`; `bot/services/alert_manager.py` · `check_disk`; `bot/services/alert_manager.py` · `check_opencode`; `bot/services/alert_manager.py` · `check_xray_reload_sidecar`; `bot/services/alert_manager.py` · `check_xui_inbounds`; `bot/services/alert_manager.py` · `check_backup` |
| B3 | Есть ли ключ среди тревог ответа. | `bot/services/alert_manager.py` · `AlertManager.run_once` |
| B4 | Ключ в множестве проверенных (или проверка множества не дала); одиночная проверка ответила «ничего» или другим ключом. Открытый ключ из `alert_state`, за который не говорит никто, лечится — если в этом тике ни одна проверка не упала. | `bot/services/alert_manager.py` · `AlertManager._judged`; `bot/services/alert_manager.py` · `AlertManager._heal_orphans` |
| B5 | «Не смог посмотреть» не значит «починилось»: ни тихого тика, ни восстановления, ни огня. | `bot/services/alert_manager.py` · `AlertManager.run_once` |
| B6 | Серия сбрасывается; открытый ключ закрывается после 5 тихих тиков подряд. | `bot/services/alert_manager.py` · `AlertManager._mark_healthy` |
| B7 | У protocol_down, inbound_drop, healthcheck и reach пауза и ACK обнуляются, «✅ Восстановилось: …» уходит в топик форума, если о тревоге объявляли; запасной лички нет — критичная тревога, ушедшая админу в личку, восстановления там не получит. Прочие семейства закрываются молча, пауза остаётся. Ключ из «тихого» множества проверки (протокол выключен в каскаде: A13, F27) закрывается без сообщения, пауза и ACK обнуляются так же (§78). Если проверка дала к ключу пометку (долгий инцидент inbound_drop, F29), вместо «Восстановилось» уходит «⏹ Снято: …» с ней. | `bot/services/alert_manager.py` · `AlertManager._closing`; `bot/services/alert_manager.py` · `AlertManager._mark_healthy`; `bot/services/alert_manager.py` · `AlertManager.run_once`; `bot/services/alert_manager.py` · `RECOVERY_PREFIXES` |
| B8 | Серия не меньше `min_cycles` тревоги; ACK не действует; у тревоги с `repeat=False` ключ ещё не открыт; с прошлого огня прошло 2 ч. | `bot/services/alert_manager.py` · `AlertManager._process_alert` |
| B9 | В этот тик ничего не шлём. | `bot/services/alert_manager.py` · `AlertManager._process_alert` |
| B10 | Тревога всегда пишется в `alert_history`; ключ помечается открытым, время открытия — в `alert_state`. | `bot/services/alert_manager.py` · `AlertManager._fire`; `bot/services/alert_manager.py` · `AlertManager._persist_alert`; `bot/services/alert_manager.py` · `AlertManager._save_state` |
| B11 | В Telegram — только critical (порог `ALERT_TG_MIN_SEVERITY`, по умолчанию critical) и не префиксы dpi_short, dpi_hsfail, dpi_hsfail_users, dpi_rst. | `bot/services/alert_manager.py` · `AlertManager._fire`; `bot/services/alert_manager.py` · `DASHBOARD_ONLY_PREFIXES` |
| B12 | Видна во вкладке «Алерты» дашборда, ACK — кнопкой там же (тот же `ack`). | `bot/core/web_server.py` · `WebAppServer.handle_admin_alerts_get`; `bot/core/web_server.py` · `WebAppServer.handle_admin_alerts_ack` |
| B13 | В `FORUM_GROUP_ID` / `TOPIC_AI` с подписью «Цикл N; ack заглушит на 6 ч»; ЛС супер-админа — только для critical и только если форум не принял сообщение. | `bot/services/alert_manager.py` · `AlertManager._deliver_to_admin` |
| B14 | Кнопка `alert_ack:<key>`, только админ: ACK на 6 ч, серия сброшена, строки `alert_history` отмечены; к сообщению дописывается «Подтверждено · тише на 6 ч». Из Telegram `alert_history` пишет `acked_by = system`, не id админа. | `bot/handlers/callbacks/admin.py` · `AlertAckHandler.handle`; `bot/services/alert_manager.py` · `AlertManager.ack` |
| B15 | Семейство ключа и флаг тревоги `agent`. | `bot/services/alert_manager.py` · `AlertManager._fire` |
| B16 | Все тревоги protocol_down и inbound_drop этого тика (кроме `inbound_drop:no_reports` и `inbound_drop:empty_reports`) — одним ходом в конце тика, в фоновом потоке; не больше 2 ходов одновременно, один на ключ, 300 с. | `bot/services/alert_manager.py` · `AlertManager._kick_protocol_batch`; `bot/services/alert_manager.py` · `AlertManager._spawn_agent_worker`; `bot/services/alert_manager.py` · `PROTOCOL_AGENT_MAX_CONCURRENT` |
| B17 | dpi_hsfail, dpi_rst (и dpi_short, которая не срабатывает, F16): только если в ASN есть наши юзеры (`users.last_asn`, или `sub_fetches` / `hy2_auth_log` за 7 дней); не больше 2 ходов одновременно, лишние пропускаются; 600 с. Ответ — в `alert_history.kimi_analysis`, в чат не идёт. | `bot/services/alert_manager.py` · `AlertManager._kick_dpi_agent`; `bot/services/alert_manager.py` · `AlertManager._asn_has_our_users` |
| B18 | Тревоги с `agent=False` (DPI во время затора туннеля, dpi_hsfail_users) и остальные семейства: lockdown, healthcheck, reach, хост, бэкап. | `bot/services/alert_manager.py` · `AlertManager._fire` |
| B19 | Клиент по `AGENT_BACKEND` (Hermes на entry или прежний OpenCode), новая сессия `proto-alert:<key>:<время>`. Промпт: первой командой `python3 /opt/vpn-bot/scripts/protocol_healthcheck.py`, ответ ИТОГ / ПОДОЗРЕВАЕМЫЙ / СЛЕДУЮЩАЯ КОМАНДА / ДЕЙСТВИЕ, самому ничего не менять. | `bot/services/alert_manager.py` · `AlertManager._kick_agent`; `bot/services/alert_manager.py` · `_protocol_agent_prompt`; `bot/services/agent_factory.py` · `build_agent_client`; `bot/services/hermes_client.py` · `HermesAgentClient.ask` |
| B20 | Пришёл непустой ответ; квота, тайм-аут, ошибка или пустой ответ — «нет». | `bot/services/alert_manager.py` · `AlertManager._kick_agent` |
| B21 | «🤖 Агент не ответил по ‹key›: ‹почему›. Сводка без агента — /protocols» туда, куда ушла тревога; у тревоги только в дашборде — лишь лог. | `bot/services/alert_manager.py` · `AlertManager._post_agent_silence` |
| B22 | Ответ (до 8000 знаков) — в `kimi_analysis` каждой строки хода; в топик — «🤖 Диагностика по алерту …», до 3500 знаков. | `bot/services/alert_manager.py` · `AlertManager._kick_agent`; `bot/services/alert_manager.py` · `AlertManager._post_agent_followup` |
| B23 | Строка «ДЕЙСТВИЕ:» ровно `restart_xray` или `demote <протокол>` даёт кнопку `agent_act:<действие>:<арг>:<время>`; иначе кнопки нет. | `bot/services/agent_actions.py` · `parse`; `bot/services/agent_actions.py` · `keyboard` |
| B24 | Только админ; кнопка старше 2 ч отклоняется; одна кнопка — один запуск (память процесса и аудит). `restart_xray` — перезапуск xray через API панели exit, `demote` — ручное понижение на 6 ч (`cascade_manual`). Аудит `agent_action_<действие>`; результат дописывается в сообщение, иначе — в тот же топик. | `bot/handlers/callbacks/admin.py` · `AgentActionHandler.handle`; `bot/services/agent_actions.py` · `parse_callback`; `bot/services/agent_actions.py` · `execute`; `bot/services/agent_actions.py` · `already_done` |
| B25 | Карточка без модели: пробы, bulk, сессии hy2, путь к exit, сверка панели, тревоги за 6 ч. | `bot/handlers/admin/ops.py` · `AdminOpsMixin.show_protocols`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._build_protocols_report` |
| C1 | Таймер `protocol-healthcheck` (systemd, раз в 15 мин, root на entry; ставит `scripts/install_protocol_healthcheck.sh`) запускает копию скрипта с `--post http://127.0.0.1:8080/api/healthcheck/report` (§50). | `scripts/protocol_healthcheck.py` · `main` |
| C2 | Три слоя параллельно; у A и C свой тайм-аут, B — цепочка команд по 10 с без общего предела (`TIMEOUT_B` объявлен, но не используется): A — `bot.db` (строки проб, тревоги, `/health`, сверка полей клиентов панели); B — entry (сервисы, сайдкары, правила UDP для hy2, ретранслятор SSH, туннели); C — exit одним ssh (xray, кого он пускает против записей панели (часть 11), hysteria, сертификат Reality-dest, порт-хоп, что видно туннельному юзеру, ssh-exit и xhr-exit). Несобранный слой — FAILED, а не OK. | `scripts/protocol_healthcheck.py` · `collect_all`; `scripts/protocol_healthcheck.py` · `collect_layer_a`; `scripts/protocol_healthcheck.py` · `collect_layer_b`; `scripts/protocol_healthcheck.py` · `collect_layer_c` |
| C3 | Слой B: sshd-сессии со слушателями на 127.0.0.1 — открытые файлы против лимита и очереди accept, прочитанные дважды с паузой 2 с (§64). | `scripts/protocol_healthcheck.py` · `collect_entry_tunnels`; `scripts/protocol_healthcheck.py` · `entry_tunnels` |
| C4 | Состояние каждого протокола OK, DEGRADED, DOWN, UNKNOWN или OFF и код выхода 0/1/2 (2 — «не смог посмотреть»). Находки: сертификат dest (больше 7000 Б — warn, больше 8000 — critical), юниты hysteria и shadow-tls, путь UDP с entry до exit, порт-хоп, сверка панели, что видно туннельному юзеру на exit, ssh-exit и xhr-exit, `entry_tunnel:fd` (половина лимита файлов и больше) и `entry_tunnel:queue` (очередь в обоих чтениях) — оба critical; сертификаты (§78): `entry_tls:sub` и `exit_tls:<юнит>` — чужое имя, истёк или клиент не принимает цепочку — critical, меньше 20 дней — warn, меньше 7 — critical; `acme_paths` — два домена ставятся в один файл или в файл hysteria ставится не имя hy2 — critical; `entry_fresh:hy2` — новая сессия hy2 не встала дважды — critical, и hy2 DOWN при зелёных пробах; не прочитанное — `exit_tls_unread`, `entry_fresh_unread:hy2` (warn); `exit_front` (warn) — фронт «первым говорит сервер» на exit не работает, а бот шлёт туда NekoVPN (§81); `exit_users:lost` (critical) и `exit_users:sync` (warn) — часть 11 (§87). Плюс список ключей, которые этот прогон не смог посмотреть. | `scripts/protocol_healthcheck.py` · `assess`; `scripts/protocol_healthcheck.py` · `entry_tls_verdict`; `scripts/protocol_healthcheck.py` · `exit_tls_verdict`; `scripts/protocol_healthcheck.py` · `acme_verdict`; `scripts/protocol_healthcheck.py` · `entry_fresh_verdict`; `scripts/protocol_healthcheck.py` · `findings_for`; `scripts/protocol_healthcheck.py` · `unjudged_for`; `scripts/protocol_healthcheck.py` · `exit_code_for` |
| C5 | Отчёт без сырых слоёв, заголовок `X-DPI-Token` из `DPI_REPORT_TOKEN` в `/opt/vpn-bot/.env`. | `scripts/protocol_healthcheck.py` · `post_report`; `bot/core/web_server.py` · `WebAppServer.handle_healthcheck_report` |
| C6 | Тот же токен, что у отчёта exit (сравнение в постоянное время); тело до 256 КБ — по длине и по прочитанному; JSON-объект. | `bot/core/web_server.py` · `WebAppServer.handle_healthcheck_report`; `bot/core/web_server.py` · `WebAppServer._dpi_token_ok` |
| C7 | 403, 413 или 400; не записалось — 500. | `bot/core/web_server.py` · `WebAppServer.handle_healthcheck_report` |
| C8 | Строка с кодом, вердиктом и отчётом; хранится 7 дней, новейшая — всегда. | `bot/core/web_server.py` · `WebAppServer._store_healthcheck` |
| C9 | Проверка в тике тревог (B2) читает 3 новейших отчёта; ошибка чтения — ни одного вердикта. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C10 | Таблица пуста — таймер не установлен. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C11 | Нечего сказать, тревог нет. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C12 | Новейшему отчёту больше 45 мин. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C13 | «Скрипт проверки не присылал отчёт …», critical, после 2 тиков; находки не проверяются и остаются как были. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C14 | Слой не был `ok` ни в одном из 3 последних отчётов, какой бы ни был код выхода. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C15 | «Скрипт проверки 3 раза подряд не смог посмотреть слой …», critical. | `bot/services/alert_manager.py` · `check_healthcheck` |
| C16 | Каждая находка — тревога `healthcheck:<key>` (critical или warn, с первого тика, в деталях — следующая команда), без хода агента. Находка с `repeat: false` — одно сообщение на инцидент (S23). Находки слоя, который в этот раз не смотрел, и ключи из списка «не смог посмотреть» остаются как были. Ключи `entry_*` — слой B (entry), панели — A, прочие — C. | `bot/services/alert_manager.py` · `check_healthcheck`; `bot/services/alert_manager.py` · `_finding_layer` |
| C17 | Открытая `healthcheck:entry_tunnel:*` (или закрытая внутри окна читателя) — затор нашего туннеля: DPI-тревоги по рукопожатиям становятся warn без агента (F15), R3 DPIMonitor замирает (D9). `reach:exit` затором не считается. | `bot/services/tunnel_jam.py` · `jams` |
| C18 | Проверка в том же 60-секундном тике (§61): цели — `EXIT_NODE_IP:443` и каждый транзит из `EXIT_TRANSITS` (`имя=ip:порт`, только IP-адреса). | `bot/services/alert_manager.py` · `check_exit_reach`; `bot/services/exit_reach.py` · `targets`; `bot/services/exit_reach.py` · `parse_transits` |
| C19 | Нет ни `EXIT_NODE_IP`, ни транзитов. | `bot/services/alert_manager.py` · `check_exit_reach` |
| C20 | Пустой ответ: открытые `reach:*` лечатся. | `bot/services/alert_manager.py` · `check_exit_reach` |
| C21 | Все цели разом: TCP (4 с), заголовок PROXY v2 с источником-меткой 192.0.2.44, TLS с `SNI_VALUE` (4 с) — как соединение haproxy за пользователя. Тик ждёт самую медленную цель, до ~12 с. | `bot/services/exit_reach.py` · `probe_all`; `bot/services/exit_reach.py` · `probe`; `bot/services/exit_reach.py` · `proxy_header` |
| C22 | Результат — для строки «🛣 Пути к exit» в /protocols; смена состояния пути — в лог. | `bot/services/exit_reach.py` · `record`; `bot/services/exit_reach.py` · `reach_line` |
| C23 | Прямой путь не прошёл — `reach:exit`, critical: транзит проходит — «Адрес exit … не принимает соединения из России»; не проходит, но отчёт exit моложе 15 мин — «…, exit жив»; иначе «exit … не отвечает». Транзит не прошёл — `reach:via:<имя>`: critical, если прямой тоже закрыт, иначе warn. | `bot/services/exit_reach.py` · `verdict`; `bot/services/exit_reach.py` · `report_is_fresh`; `bot/services/alert_manager.py` · `_exit_report_age_min` |
| C24 | После 2 неудачных минут; `repeat=False` — одно сообщение на инцидент, без повтора раз в 2 ч; восстановление публикуется, следующий инцидент снова пейджит. | `bot/services/alert_manager.py` · `check_exit_reach`; `bot/services/exit_reach.py` · `MIN_CYCLES` |
| C25 | Слой B: TLS на 127.0.0.1 к порту адреса подписок с его именем (первый из `SUB_PUBLIC_URL` и `SUB_MIRROR_URLS`, чей хост — `ENTRY_PUBLIC_HOST`: публичный адрес может стоять на зеркале, §60, §81), системные CA, как у клиента; не принят — второе рукопожатие без проверки, чтобы назвать, что отдают. Слой C: `tls.cert` из конфига каждого hysteria, имена и конец сертификата в файле; где acme.sh ставит каждый домен (`/root/.acme.sh/*/<домен>.conf`: только `Le_Domain`, `Le_Alt`, `Le_NextRenewTimeStr`, `Le_Real*Path`). Имя hy2 — `HY2_SNI`, иначе `HY2_HOST` из `.env` (§78). | `scripts/protocol_healthcheck.py` · `collect_env`; `scripts/protocol_healthcheck.py` · `entry_sub_url`; `scripts/protocol_healthcheck.py` · `collect_entry_tls`; `scripts/protocol_healthcheck.py` · `hy_tls_facts`; `scripts/protocol_healthcheck.py` · `acme_installs`; `scripts/protocol_healthcheck.py` · `cert_file_facts` |
| C26 | Разовый sing-box в контейнере probe-proxy с копией outbound, куда проба шлёт hy2, на 127.0.0.1:189xx, и один запрос через него: новое рукопожатие, а не долгая сессия пробы (её «client connected» был за сутки до 04.12). Вторая попытка — только после неудачи, новым процессом и к другой цели. Конфиг — через stdin, живёт в /tmp контейнера под `timeout`; в ответе пароли и токены вычищены (§78). | `scripts/protocol_healthcheck.py` · `collect_hy2_fresh`; `scripts/protocol_healthcheck.py` · `fresh_config`; `scripts/protocol_healthcheck.py` · `parse_fresh_output`; `scripts/protocol_healthcheck.py` · `collect_all` |
| C27 | Слой B: хвосты `/var/log/haproxy.log.1` и `/var/log/haproxy.log`, подключения снаружи к `xray_in` (:8443) за 120 мин — с ответом сервера и без единого байта, и строки `wait_https`: приём обычных клиентов (§86) пишет только тех, кто за 20 с ничего не прислал; loopback, частные и link-local адреса не считаются, строка — только с меткой RFC 3339 от rsyslog. Находка `entry_front:silent`, critical: пустых 15 и больше, с данными меньше 5 % — фильтр перед адресом entry пропускает TCP, но не ClientHello (§80). Журнал не прочитан или ни одной понятной метки — ключ не смотрели. | `scripts/protocol_healthcheck.py` · `collect_entry_front`; `scripts/protocol_healthcheck.py` · `parse_front_log`; `scripts/protocol_healthcheck.py` · `entry_front_verdict` |
| C28 | Рядом со слоями: для каждой цели из `RU_REACH_TARGETS` в `.env` бота (`host:port[/путь]`, не больше трёх; пусто — ничего не спрашиваем) Globalping делает HTTPS HEAD с 6 проб в сетях пользователей РФ (тег `eyeball-network`: датацентры видят не то), как телефон пользователя. Находка `entry_ru:<host>:<port>`, critical: из 4 и больше законченных проб две трети и больше упали по таймауту до конца TLS (§80). Запрос к Globalping, который не прошёл (исходящие entry тоже режут), повторяется до конца окна в 60 с; замер так и не принят, не кончился за 60 с или проб меньше 4 — ключ не смотрели. | `scripts/protocol_healthcheck.py` · `parse_ru_targets`; `scripts/protocol_healthcheck.py` · `collect_ru_reach`; `scripts/protocol_healthcheck.py` · `summarize_ru_reach`; `scripts/protocol_healthcheck.py` · `ru_reach_verdict`; `scripts/protocol_healthcheck.py` · `collect_all` |
| C34 | Слой B, когда на entry включён приём обычных клиентов (`nekovpn-wait-front`, §86): служба работает, на 2453 и 2454 первые семь байт приходят клиенту, который молчит, а рукопожатие TLS после них доводит до конца служба за приёмом (shadow-tls, haproxy → nginx), правила nft уводят туда 443 и 8443 и держат клиента (окно 0 в SYN-ACK). Не ответили — ещё один взгляд через 3 с. Чего-то нет — `entry_front:wait`, critical, в тексте — чего. Не поставлен — смотреть нечего; systemctl или nft не ответили — ключ не смотрели. Через приём идёт весь вход пользователей на 443 и 8443. | `scripts/protocol_healthcheck.py` · `collect_wait_front`; `scripts/protocol_healthcheck.py` · `_ask_front`; `scripts/protocol_healthcheck.py` · `wait_front_verdict`; `scripts/protocol_healthcheck.py` · `collect_layer_b` |
| D1 | Джоба `dpi_monitor` раз в `DPI_MONITOR_INTERVAL_MIN` (10 мин); ошибка внутри — строка в логе, джоба жива (§29). | `bot/services/notifications.py` · `NotificationService._dpi_monitor_sync`; `bot/services/dpi_monitor.py` · `DPIMonitor.run_once` |
| D2 | `app_settings.dpi_monitor_enabled` (его переключает `/cascade on` / `off`), без записи — настройка `DPI_MONITOR_ENABLED`. | `bot/services/dpi_monitor.py` · `DPIMonitor.is_enabled` |
| D3 | Ни понижений, ни возвратов, ни детектора lockdown; состояние не трогается. Так же, когда `app_settings` не читается: пустое состояние стёрло бы все понижения. | `bot/services/dpi_monitor.py` · `DPIMonitor.run_once` |
| D4 | Окно проб как у пейджера (A11), только включённые протоколы каскада (de и ssh — никогда): dark — R1, degraded — R2. bulk: 3 новейшие загрузки протокола partial или timeout, его окно HEAD оценено, а новейшая загрузка другого протокола прошла (§55). | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_probe`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_bulk` |
| D5 | Только degraded: подключения юзеров на exit за окно проб (45 мин) — от половины до двух медиан тех же 45 мин за 7 дней (не меньше 4 дней с отчётами, медиана от 20). Для reality, ws, stls; hy2 и dark не ветируются. | `bot/services/dpi_monitor.py` · `DPIMonitor._users_connect_normally` |
| D6 | Деградация снимается с сигналов, вето — в лог и в `vetoed`. | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_probe` |
| D7 | По строкам `client_probe` за 2 ч (часть 7): client_dark (R6) по сети, client_dark_global (R6g) по сетям, и кто прошёл — для возврата. | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_client_dark`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_client_dark_global`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_client_alive` |
| D8 | R3 `reality_asn`: строки `dpi_metrics` reality за 2 ч по ASN, сбоев от 30 и не меньше 2 × подключений (корзины `*…*` не в счёт). R4 `udp_storm_asn`: юзер с 30+ allow в `hy2_auth_log` за 2 ч → hy2 и hy2t его `users.last_asn`. R5 `user_reports_asn`: 2+ разных юзера с жалобой «не работает» (кнопка или /sos) из одного ASN за 6 ч → голова действующего каскада этого ASN, не больше 2 на ASN. | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_reality_asn`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_udp_storm`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_reports`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_asn_heads`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection`; `bot/services/sos.py` · `SosService._record` |
| D9 | Сборщик бросил исключение; новейшая строка проб старше 45 мин (правила проб); `healthcheck:entry_tunnel:*` открыта или закрылась за 2 ч, или `alert_state` не читается (R3, §66). | `bot/services/dpi_monitor.py` · `DPIMonitor.collect_signals`; `bot/services/dpi_monitor.py` · `DPIMonitor._freeze_for_tunnel_jam`; `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate` |
| D10 | Правило без вердикта: его понижения и недостроенные серии не двигаются ни в какую сторону; остальные правила работают. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate` |
| D11 | `cascade_auto` и `dpi_monitor_state` читаются напрямую из sqlite; ошибка чтения — пропуск прогона. | `bot/services/dpi_monitor.py` · `DPIMonitor.load_state`; `bot/services/dpi_monitor.py` · `DPIMonitor._read_setting` |
| D12 | Измерено от 2 включённых протоколов, и все dark: авария выше по течению, DPIMonitor ничего не двигает. Пейджер шлёт `protocol_down:all`, только если и выключенные протоколы не отвечают; если выключенный (например, hy2t) ещё отвечает, уходят отдельные критичные тревоги по каждому протоколу. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate`; `bot/services/alert_manager.py` · `check_protocol_probe_down` |
| D13 | Изменений нет, серии не растут и не сбрасываются. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate` |
| D14 | Цель — `global:<p>` или `asn:<ASN>:<p>`. Горит правило — bad +1; цель понижена и её правило молчит — good +1; у правила нет вердикта (нет окна, нет данных клиентов) — ждём. Два правила на одну цель: понижает старшее — probe_dark, probe_degraded, probe_bulk, client_dark_global, client_dark, reality_asn, udp_storm_asn, user_reports_asn. Понижённой целью дальше владеет правило, записанное в состоянии: старшее, загоревшееся позже, не в счёт, и цель вернётся, когда замолчит её правило (потом её может понизить старшее). | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate`; `bot/services/dpi_monitor.py` · `RULE_RANK` |
| D15 | bad не меньше 2 (~20 мин) и с прошлого изменения цели 30 мин. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate`; `bot/services/dpi_monitor.py` · `DEMOTE_AFTER_BAD`; `bot/services/dpi_monitor.py` · `MIN_CHANGE_GAP_MIN` |
| D16 | Запись в `cascade_auto` с правилом и уликой; не больше 2 понижений за прогон, по старшинству правил. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate`; `bot/services/dpi_monitor.py` · `MAX_CHANGES_PER_RUN` |
| D17 | good не меньше 6, вдвое больше за каждое повторное понижение за сутки (6, 12, 24, 48), и 30 мин с прошлого изменения. | `bot/services/dpi_monitor.py` · `restore_after`; `bot/services/dpi_monitor.py` · `RESTORE_AFTER_GOOD` |
| D18 | Удаление из `cascade_auto`; не больше 2 возвратов за прогон. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate`; `bot/services/dpi_monitor.py` · `MAX_RESTORES_PER_RUN` |
| D19 | Сначала `cascade_auto` (не записался — прогон прерван до аудита и сообщения), потом серии в `dpi_monitor_state` — каждый прогон. | `bot/services/dpi_monitor.py` · `DPIMonitor.apply_changes`; `bot/services/dpi_monitor.py` · `DPIMonitor.save_state` |
| D20 | Строка `admin_actions` (dpi_monitor, cascade_auto_demote или cascade_auto_restore) на каждое изменение и одно сообщение за прогон в `FORUM_GROUP_ID` / `TOPIC_AI`: «🔁 Каскад: ws → в конец … Отменить: /cascade reset». В ЛС — никогда. | `bot/services/dpi_monitor.py` · `DPIMonitor._notify`; `bot/services/dpi_monitor.py` · `DPIMonitor._send_topic`; `bot/services/dpi_monitor.py` · `format_changes_html` |
| D21 | Порядок для юзера: база оператора → lockdown → понижённые (`cascade_auto` глобально и своего ASN, ручные `cascade_manual`) в конец → фильтр тарифа. Что это меняет в профиле — [06](06-subscription-serving.md). | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_auto_demotions` |
| D22 | Пишут юзерам только применённые понижения client_dark (G13). | `bot/services/dpi_monitor.py` · `DPIMonitor._reverse_sos` |
| D23 | После каскада, на тех же сигналах проб (часть 5); ошибка детектора не отменяет прогон. | `bot/services/dpi_monitor.py` · `DPIMonitor._run_lockdown` |
| D24 | `/cascade` — порядок, авто- и ручные понижения, последний прогон; `/cascade reset` — снять все авто- и ручные понижения и серии; `/cascade off` / `on` — пауза монитора (действующие понижения остаются); `/cascade demote <p> [ASN] [ttl]` и `restore` — ручные понижения (6 ч по умолчанию, до 7 дней), монитор их не трогает. | `bot/handlers/admin/ops.py` · `AdminOpsMixin.show_cascade`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._cascade_reset`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._cascade_toggle`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._cascade_demote`; `bot/services/dpi_monitor.py` · `DPIMonitor.reset`; `bot/services/cascade_manual.py` · `demote` |
| E1 | В конце прогона DPIMonitor, после каскада, на тех же сигналах проб (только включённые протоколы); упавший сборщик проб считается «пробы устарели». Пока монитор выключен (`/cascade off`), детектор не работает (§30). | `bot/services/dpi_monitor.py` · `DPIMonitor._run_lockdown` |
| E2 | `app_settings.lockdown_mode` читается строго: ошибка sqlite не считается «записи нет». | `bot/services/dpi_monitor.py` · `DPIMonitor._run_lockdown`; `bot/services/dpi_monitor.py` · `DPIMonitor._read_setting` |
| E3 | Предупреждение в лог, ничего не пишется. | `bot/services/dpi_monitor.py` · `DPIMonitor._run_lockdown` |
| E4 | Новейшая строка проб не старше 45 мин, и сборщик проб не упал. | `bot/services/lockdown.py` · `evaluate_lockdown` |
| E5 | Нет вердикта: из точки entry обрыв канала (сайдкар, entry→exit, exit) и белый список неотличимы, а пейджер уже шлёт тревогу. Так же — при неоднозначной картине. | `bot/services/lockdown.py` · `evaluate_lockdown` |
| E6 | ws (фронт через Cloudflare) измерен и dark. | `bot/services/lockdown.py` · `evaluate_lockdown`; `bot/services/lockdown.py` · `FRONTED_PROTOCOLS` |
| E7 | Сигнатура белого списка: из прямых (reality, hy2, hy2t, stls, xhr) измерены хотя бы 2 и все dark, ws измерен и жив. | `bot/services/lockdown.py` · `evaluate_lockdown`; `bot/services/lockdown.py` · `DIRECT_PROTOCOLS`; `bot/services/lockdown.py` · `MIN_DIRECT_MEASURED` |
| E8 | Серия «сигнатура» растёт, серия «здоров» обнуляется. | `bot/services/lockdown.py` · `evaluate_lockdown` |
| E9 | Живы хотя бы 2 прямых протокола. | `bot/services/lockdown.py` · `evaluate_lockdown`; `bot/services/lockdown.py` · `MIN_DIRECT_ALIVE` |
| E10 | Серия «здоров» растёт, серия «сигнатура» обнуляется. | `bot/services/lockdown.py` · `evaluate_lockdown` |
| E11 | Режим auto, `streak_on` не меньше 2 (~20 мин), lockdown ещё не активен. | `bot/services/lockdown.py` · `evaluate_lockdown`; `bot/services/lockdown.py` · `ON_AFTER` |
| E12 | Режимы on и off закрепляют состояние: детектор только считает серии (их показывает `/lockdown`). Изменившиеся серии записываются в `lockdown_mode`. | `bot/services/lockdown.py` · `evaluate_lockdown`; `bot/services/lockdown.py` · `save_lockdown` |
| E13 | Активен с этого момента, `by` = `auto:probe_signature`, причина — улика. | `bot/services/lockdown.py` · `evaluate_lockdown` |
| E14 | Режим auto, `streak_off` не меньше 12 (~2 ч), и `by` начинается с `auto:` — детектор снимает только то, что включил сам. | `bot/services/lockdown.py` · `evaluate_lockdown`; `bot/services/lockdown.py` · `OFF_AFTER` |
| E15 | Не активен. | `bot/services/lockdown.py` · `evaluate_lockdown` |
| E16 | Сначала `lockdown_mode` (не записалось — события нет), потом `admin_actions` (dpi_monitor, lockdown_auto_on или lockdown_auto_off) и одно сообщение в `TOPIC_AI`: «🔒 LOCKDOWN включён автоматически … Снять: /lockdown off». | `bot/services/dpi_monitor.py` · `DPIMonitor._run_lockdown`; `bot/services/lockdown.py` · `save_lockdown`; `bot/services/lockdown.py` · `format_lockdown_html`; `bot/services/dpi_monitor.py` · `DPIMonitor._send_topic` |
| E17 | Пока активен: каскад проецируется на `LOCKDOWN_ORDER` (ws, stls, xhr, reality, hy2, hy2t) или на `cascade_lockdown` оператора — до понижений DPIMonitor; при `lockdown_front_evidence` = 1 ws ведёт только в сети, где его видно (G24); sing-box-профиль шлёт DNS через туннель. Подробно — [06](06-subscription-serving.md). | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order`; `bot/services/lockdown.py` · `is_lockdown_active`; `bot/services/lockdown.py` · `apply_lockdown_order` |
| E18 | Пока активен: «LOCKDOWN активен (by, с …)», critical, с первого тика, повтор раз в 2 ч; без агента и без «Восстановилось». | `bot/services/alert_manager.py` · `check_lockdown_active` |
| E19 | `/lockdown` — режим, серии, порядки для demo и paid; `on` — активен сейчас, детектор не снимет; `off` — не активен, детектор не включит; `auto` — решение детектору, активность не меняется. Аудит `lockdown_set`. | `bot/handlers/admin/ops.py` · `AdminOpsMixin.show_lockdown`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._lockdown_set`; `bot/handlers/admin/ops.py` · `set_lockdown_mode`; `bot/services/lockdown.py` · `set_mode` |
| F1 | Таймер `exit-dpi-reporter` на exit (systemd, раз в 5 мин; скрипт копируется в `/usr/local/bin` вручную). | `scripts/exit_dpi_reporter.py` · `run_once` |
| F2 | Только новые байты `access.log` и `error.log` xray (смещения в state-файле; после copytruncate — с нуля; бэклог больше 20 МБ — к хвосту): принятые подключения по инбаундам с адресами, присутствие и использование протоколов юзерами; из журнала hysteria — пары connect/disconnect в сессии hy2 (пробный клиент не в счёт). | `scripts/exit_dpi_reporter.py` · `read_new_lines`; `scripts/exit_dpi_reporter.py` · `parse_access`; `scripts/exit_dpi_reporter.py` · `parse_presence`; `scripts/exit_dpi_reporter.py` · `parse_usage`; `scripts/exit_dpi_reporter.py` · `read_hysteria_events`; `scripts/exit_dpi_reporter.py` · `pair_sessions` |
| F3 | Адреса, с которых входили наши юзеры, помнятся 24 ч (IPv6 — по /64, до 50 000). Отказ REALITY с такого адреса — `origin: user`, прочие — `unknown`; отказы ss2022 и ws всегда `unknown` (§66). | `scripts/exit_dpi_reporter.py` · `remember_user_addresses`; `scripts/exit_dpi_reporter.py` · `parse_rejects`; `scripts/exit_dpi_reporter.py` · `addr_key` |
| F4 | Отчёт уходит каждый раз, и пустой; по https на хоп entry :8448 с пином сертификата. Смещения, курсор журнала и память адресов сдвигаются, только если бот ответил ok. | `scripts/exit_dpi_reporter.py` · `post_report`; `scripts/exit_dpi_reporter.py` · `bot_problem` |
| F5 | Неверный токен — 403, и exit пошлёт то же окно через 5 мин. | `bot/core/web_server.py` · `WebAppServer.handle_dpi_exit_report`; `bot/core/web_server.py` · `WebAppServer._dpi_token_ok` |
| F6 | `user_presence` (последний инбаунд юзера, для /onlines), `hy2_sessions` (причина конца, без дублей), после строк DPI — `protocol_usage` по дням (для /usage и G24). | `bot/core/web_server.py` · `WebAppServer._store_presence`; `bot/core/web_server.py` · `WebAppServer._store_hy2_sessions`; `bot/core/web_server.py` · `WebAppServer._store_protocol_usage_from` |
| F7 | Корзина — (страна, ASN, инбаунд) по geoip; наши адреса уходят в `*TUNNEL*` и никогда не считаются юзерскими; метка проверки пути 192.0.2.44 выбрасывается. В строке: подключения, сбои, `hsfail_users` (NULL — не разделено), топ-10 незнакомых адресов и адресов юзеров. Не вставилось — 500, окно придёт снова. | `bot/core/web_server.py` · `WebAppServer._dpi_exit_rows`; `bot/core/web_server.py` · `WebAppServer._is_own_address` |
| F8 | Строка на каждый отчёт, даже пустой: «exit не прислал» отличается от «никто не подключился». | `bot/core/web_server.py` · `WebAppServer._store_exit_heartbeat` |
| F9 | Джоба `dpi_collect`: allow и deny из `hy2_auth_log` за 5 мин (его пишет колбэк авторизации hy2) → строки `hy2-8400` по стране и ASN; дельта TCP-обрывов хоста → строка `*GLOBAL*`. | `bot/services/notifications.py` · `NotificationService._dpi_collect_sync`; `bot/services/notifications.py` · `NotificationService._dpi_hy2_rows`; `bot/core/web_server.py` · `WebAppServer.handle_hy2_auth` |
| F10 | По стране и ASN: сбои за час против среднего за 7 дней; тревога от 5 в час и от 5 × нормы (без нормы — от 20 в час). Корзины без страны и `*GLOBAL*` не в счёт. | `bot/services/alert_manager.py` · `_read_dpi_buckets`; `bot/services/alert_manager.py` · `_hsfail_ratio`; `bot/services/alert_manager.py` · `_read_dpi_addresses` |
| F11 | Сбои с адресов юзеров (`hsfail_users`) и остальные считаются двумя проверками отдельно; неразделённые строки идут к незнакомым. | `bot/services/alert_manager.py` · `check_dpi_handshake_users`; `bot/services/alert_manager.py` · `check_dpi_handshake_spike` |
| F12 | «Users' handshakes fail, not probing …», после 2 тиков; только дашборд, без агента; корзины `*TUNNEL*` и без страны не в счёт. | `bot/services/alert_manager.py` · `check_dpi_handshake_users` |
| F13 | «Probing? RU/AS… hsfail N/h from K unknown addresses …» (или «…, users not told apart»), после 2 тиков; дашборд; агент — если в ASN есть наши (B17). При нуле подключений нужно от 30 в час. | `bot/services/alert_manager.py` · `check_dpi_handshake_spike` |
| F14 | `healthcheck:entry_tunnel:*` открыта или закрылась в этом часе (C17). | `bot/services/alert_manager.py` · `_jam_window`; `bot/services/alert_manager.py` · `_tunnel_jams`; `bot/services/tunnel_jam.py` · `jams` |
| F15 | Заголовок «— during an entry tunnel jam», деталь с ключом и временем затора, warn, `agent=False`. Без затора — warn или critical (больше 20 × нормы), всё равно только дашборд. | `bot/services/alert_manager.py` · `_jam_note`; `bot/services/alert_manager.py` · `check_dpi_handshake_spike` |
| F16 | dpi_rst: обрывы TCP хоста от 200 в час и на 200 % выше нормы, только дашборд. dpi_short (доля коротких сессий от 40 % при 50+ подключениях) не срабатывает никогда: оба писателя `dpi_metrics` кладут `short_session_count = 0` — ни access.log, ни hy2 не дают длину сессии. | `bot/services/alert_manager.py` · `check_dpi_short_sessions`; `bot/services/alert_manager.py` · `check_dpi_rst_spike`; `bot/core/web_server.py` · `WebAppServer._dpi_exit_rows`; `bot/services/notifications.py` · `NotificationService._dpi_hy2_rows` |
| F17 | Инбаунды reality, cf-ws, ss2022, xhttp, xhr и `hy2-8400`: подключения за 8 ч в 4 блоках по 2 ч против медианы того же блока за 7 пригодных дней (ищутся до 21 дня назад); пересчёт раз в 10 мин, заодно пишется журнал понижений и выключений `cascade_demotion_spans` (§48, §78). | `bot/services/alert_manager.py` · `check_inbound_drop`; `bot/services/demotion_spans.py` · `update`; `bot/services/demotion_spans.py` · `save` |
| F18 | В каждом блоке 12+ отчётов exit из 24 (у hy2 — бот всё это время работал), 4+ пригодных дня истории, протокол не понижен для всех (`cascade_auto` или `cascade_manual` глобально) и не в хвосте после понижения или выключения в каскаде (до 24 ч). | `bot/services/alert_manager.py` · `check_inbound_drop`; `bot/services/demotion_spans.py` · `covers`; `bot/services/demotion_spans.py` · `global_demotions` |
| F19 | Ключ не проверен: открытая тревога остаётся как была, в том числе после рестарта. | `bot/services/alert_manager.py` · `check_inbound_drop` |
| F20 | Все 4 блока ниже пятой части медианы, медиана от 50. | `bot/services/alert_manager.py` · `check_inbound_drop` |
| F21 | «Подключения ws на exit упали: N за 8 ч при обычных ~M» (у hy2 — «Авторизации hy2 упали»), critical, с первого тика, ход агента протокола (B16). | `bot/services/alert_manager.py` · `check_inbound_drop` |
| F22 | Проверен и тих — тихий тик (B6). | `bot/services/alert_manager.py` · `check_inbound_drop` |
| F23 | `inbound_drop:no_reports` — отчётов exit нет 30 мин (если они когда-то были); `inbound_drop:empty_reports` — 8 ч отчётов без единой строки. Оба warn, без агента. | `bot/services/alert_manager.py` · `check_inbound_drop` |
| F24 | Джоба `dpi_daily_summary` в 09:00 UTC: сутки `dpi_metrics` → строка в `dpi_reports` (хранится 365 дней) и «📊 DPI сводка за 24ч» (conn, short, hsfail, у наших юзеров, топ-3) в `TOPIC_AI`. short всегда 0 (F16), поэтому «топ-3» — просто первые три корзины с 50+ подключениями, каждая «=0% short». | `bot/services/notifications.py` · `NotificationService._dpi_daily_summary_sync` |
| F25 | Если агент настроен: ход `dpi-daily:<время>` (240 с) по суткам «сегодня» и «вчера»; ответ — в `dpi_reports.kimi_analysis` (вкладка дашборда), в чат не идёт. | `bot/services/notifications.py` · `NotificationService._dpi_daily_summary_sync` |
| F26 | Протокол выключен в редакторе каскада, или opt-in xhr никто не включил (§78). | `bot/services/alert_manager.py` · `check_inbound_drop`; `bot/services/probe_rules.py` · `operator_disabled` |
| F27 | Ключ проверен, тревоги нет, открытая закрывается без «Восстановилось». Его часы — с последнего сохранения порядка каскада — идут в журнал `cascade_demotion_spans`: они вне базы, а после включения — хвост без вердикта, как после понижения. 2026-11-20…12-04 reality, выключенный, пейджил «0 за 8 ч при обычных ~2478» раз в 2 ч: блоки своего инцидента вне базы, и «обычным» оставались дни до выключения. | `bot/services/alert_manager.py` · `check_inbound_drop`; `bot/services/demotion_spans.py` · `switched_off_since` |
| F28 | Отчёты за 8 ч есть и протокол не понижен, но базы нет, а инцидент ключа открыт 18+ дней (`INBOUND_DROP_AGED_DAYS`, от `opened_ts`): из 21 дня назад он занял все, кроме 3, а его блоки в базу не идут. До 2026-12-06 такой ключ больше не получал вердикта: висел открытым, без «Восстановилось» и слепым к новому падению (§78). Инцидент моложе — без вердикта, как раньше, даже если историю проредила дыра в отчётах. | `bot/services/alert_manager.py` · `check_inbound_drop`; `bot/services/alert_manager.py` · `INBOUND_DROP_AGED_DAYS` |
| F29 | Ключ проверен, тревоги нет: открытая закрывается через 5 тихих тиков сообщением «⏹ Снято: …» с пометкой проверки вместо «Восстановилось» — если о тревоге объявляли; пауза и ACK обнуляются. Блоки инцидента остаются вне базы, обычное считается по дням после снятия: новое падение пейджит, когда их наберётся 4. | `bot/services/alert_manager.py` · `check_inbound_drop`; `bot/services/alert_manager.py` · `AlertManager._closing`; `bot/services/alert_manager.py` · `AlertManager._mark_healthy` |
| G1 | В Clash-профиле (FlClash, NekoVPN) у каждого протокола профиля свой провайдер `p-<proto>` (и `p-de` для резерва): проверка раз в 600 с через сам протокол, ни одна группа его не использует (§34). Профиль строит /sub — [06](06-subscription-serving.md). | `bot/services/subscription.py` · `SubscriptionService._clash_telemetry_providers`; `bot/services/subscription.py` · `SubscriptionService.telemetry_protocols` |
| G2 | 204 без тела до любых проверок: ответ не зависит ни от токена, ни от базы. | `bot/core/web_server.py` · `WebAppServer.handle_probe` |
| G3 | Токен — 32 hex-символа, группа — из выдаваемых этим развёртыванием (`p-<proto>`, emergency, `mirror-<n>`); токен переводится в chat_id по кэшу. | `bot/core/web_server.py` · `WebAppServer.handle_probe`; `bot/core/web_server.py` · `WebAppServer._probe_chat_id`; `bot/services/subscription.py` · `SubscriptionService.probe_groups` |
| G4 | Чужой токен или группа: 204, и всё. | `bot/core/web_server.py` · `WebAppServer._record_probe` |
| G5 | Фоновая задача: строка (chat_id, группа, адрес), не чаще раза в 60 с на пару (chat_id, группа). | `bot/core/web_server.py` · `WebAppServer._record_probe`; `bot/core/web_server.py` · `WebAppServer._insert_client_probe` |
| G6 | Раз в прогон монитора (D7): клиенты с живой строкой через протокол каскада за 2 ч (строки только через de — не в счёт), сеть — `users.last_asn`. Мёртв на протоколе — протокол в его профиле (активный статус, тариф, включён оператором), проходил за неделю, в окне — нет. | `bot/services/dpi_monitor.py` · `DPIMonitor._client_telemetry`; `bot/services/dpi_monitor.py` · `DPIMonitor._dead_on`; `bot/services/dpi_monitor.py` · `DPIMonitor._client_dark_offer` |
| G7 | R6 по каждой сети и протоколу. | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_client_dark` |
| G8 | Цель `asn:<ASN>:<p>`; дальше гистерезис и старшинство D14–D16. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate` |
| G9 | R6g: мёртвые клиенты из разных известных сетей, протокол не прошёл никто (§49). | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_client_dark_global` |
| G10 | Цель `global:<p>`. | `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate` |
| G11 | Нет строк — закрыто приложение, спит телефон или лежит exit: ни «мёртв», ни «жив». | `bot/services/dpi_monitor.py` · `DPIMonitor._client_telemetry` |
| G12 | Понижение client_dark возвращается, только когда кто-то в той же сети (у R6g — где угодно) снова прошёл протокол; без данных клиентов — ждём. | `bot/services/dpi_monitor.py` · `DPIMonitor._collect_client_alive`; `bot/services/dpi_monitor.py` · `DPIMonitor.evaluate` |
| G13 | После записи изменений; без бота и в dry_run — нет. Пишут только понижения client_dark по сети: R3, R4, R5 и глобальные двигают каскад молча. | `bot/services/reverse_sos.py` · `start`; `bot/services/reverse_sos.py` · `triggering` |
| G14 | `app_settings.reverse_sos_sent` читается строго. | `bot/services/reverse_sos.py` · `load_sent` |
| G15 | Лимит не прочитан или не записан — событие пропущено: лучше никому, чем дважды. | `bot/services/reverse_sos.py` · `start` |
| G16 | Юзеры с `last_asn` этой сети, статусом demo, paid или support_topic и uuid, со строкой `p-<proto>` за 24 ч. Несколько протоколов одной сети за прогон — одно сообщение. | `bot/services/reverse_sos.py` · `select_users`; `bot/services/reverse_sos.py` · `plan` |
| G17 | Отметка этого chat_id моложе 24 ч. | `bot/services/reverse_sos.py` · `on_cooldown` |
| G18 | Учитывается в аудите как cooldown. | `bot/services/reverse_sos.py` · `plan` |
| G19 | Получатели записываются до отправки: сбой отправки стоит одного сообщения, а не дубля. | `bot/services/reverse_sos.py` · `claim` |
| G20 | Фоновый поток, 50 мс между сообщениями: Telegram со ссылкой на аварийную подписку и /sos, ru или en; `ext_*` — письмо на `contact_email` без слов-триггеров SOS. | `bot/services/reverse_sos.py` · `start`; `bot/services/reverse_sos.py` · `telegram_text`; `bot/services/reverse_sos.py` · `mail_letter` |
| G21 | Строка `admin_actions` (dpi_monitor, reverse_sos, `asn:<ASN>:<p>`) на понижение и одна строка в `TOPIC_AI`. | `bot/services/reverse_sos.py` · `audit_details`; `bot/services/reverse_sos.py` · `topic_line` |
| G22 | `GET /api/admin/client_health?hours=1/6/24/168`: по сети и протоколу — живые, мёртвые, доля, с тем же правилом «протокол есть в профиле» (§35). | `bot/services/client_health.py` · `collect`; `bot/services/client_health.py` · `summarize`; `bot/core/web_server.py` · `WebAppServer.handle_admin_client_health` |
| G23 | Протокол, который клиент юзера проходил за последние 7 дней, но не прошёл ни разу за 3 ч при 12+ десятиминутных слотах через другие, уходит в конец только у него, на /sub — [06](06-subscription-serving.md). | `bot/services/personal_demotion.py` · `personal_dark` |
| G24 | При `lockdown_front_evidence` = 1 ws ведёт под lockdown только в сети, где за сутки есть строка `p-ws` или cf-ws в `protocol_usage` (E17). | `bot/services/lockdown.py` · `fronted_passes` |
| H1 | Приложение с «Помогать искать блокировки» шлёт `drop`, когда канал не работает, и `ok` раз в час при включённом VPN; этап 1 — у всех, если подписанные настройки не говорят `flags.netstat: false`, этап 2 (сота, geohash) — по выключателю юзера (§67). | `bot/services/netstat.py` · `KINDS` |
| H2 | `Authorization: NekoToken <токен /sub>`, только в таком виде; любой метод доходит до обработчика. | `bot/core/web_server.py` · `WebAppServer.handle_neko_netstat`; `bot/services/netstat.py` · `token_of` |
| H3 | Обработчик первым делом метит свой запрос: фильтр журналов aiohttp выбрасывает его записи; адрес и заголовки пересылки не читаются; в своей строке ошибки токен заменён на `[token]`. | `bot/utils/unlogged.py` · `unlogged`; `bot/core/web_server.py` · `WebAppServer.handle_neko_netstat` |
| H4 | Метод не POST. | `bot/core/web_server.py` · `WebAppServer.handle_neko_netstat` |
| H5 | 405 — не POST; 401 с `WWW-Authenticate: NekoToken` — нет токена или ключ не активен; 429 с `Retry-After`; 413 — больше 64 КБ; 400 — текст называет поле. | `bot/core/web_server.py` · `WebAppServer.handle_neko_netstat` |
| H6 | Токен ищется как у /sub, статус — demo, paid или support_topic; после проверки токен забывается. | `bot/services/subscription.py` · `SubscriptionService.find_user_by_token`; `bot/services/netstat.py` · `ACTIVE_STATUSES` |
| H7 | 30 запросов в час на токен, в памяти по HMAC токена; запрос, получивший 400, тоже считается, отказ 401 — нет. | `bot/services/netstat.py` · `RateLimiter.check`; `bot/services/netstat.py` · `key_of` |
| H8 | Тело дочитывается целиком, длина проверяется до и после; строгий разбор: неизвестное поле, NaN или повтор поля — 400; 1–100 событий; время округляется вниз до 10 мин; события старше 14 дней или на час впереди валидны, но не хранятся. | `bot/utils/request_body.py` · `read_body`; `bot/services/netstat.py` · `parse`; `bot/services/netstat.py` · `validate` |
| H9 | Строка на событие под случайным id: время, вид, сеть, оператор, сигнал, протоколы, сота и geohash (этап 2), версия приложения; ни токена, ни chat_id, ни адреса. Таблица создаётся при первой записи и в бэкап не идёт. В боте её пока никто не читает. | `bot/services/netstat.py` · `store` |
| H10 | Сохранено. | `bot/core/web_server.py` · `WebAppServer.handle_neko_netstat` |
| H11 | Джоба `netstat_cleanup`: раз в сутки, первый раз через 15 мин после старта. | `bot/services/notifications.py` · `NotificationService._cleanup_netstat_sync`; `bot/services/netstat.py` · `cleanup` |
| W1 | Таймер `nekovpn-bot-watchdog` на DE (systemd, раз в минуту): один прогон и выход. Он вне entry: пробы, тик тревог и скрипт проверки (части 1–3) стоят на entry и пишут через бота, поэтому о молчащем боте сказать было некому — 19–20.11, 21.11 и 25.11 (§64, §70, §71; план G8, шаг 1). На DE, а не на exit: exit за месяц падал трижды, и сторож упал бы вместе с ним, а с DE к боту ведут два независимых пути. Юнит без прав (`DynamicUser`), ключ и ручные настройки получает как credentials; ставит `scripts/install_bot_watchdog.sh`, копия скрипта принадлежит root. | `scripts/bot_watchdog.py` · `run_once`; `scripts/bot_watchdog.py` · `main`; `systemd/nekovpn-bot-watchdog.service`, `systemd/nekovpn-bot-watchdog.timer` |
| W2 | Один GET `/health` по каждому пути, все разом: у каждого шага запроса 8 с, на все пути вместе 20 с. Путь ответил — HTTP 200 и `status: healthy` в теле. Иначе отказ, и причина идёт в сообщение: код HTTP, таймаут, порт закрыт, ошибка TLS, имя не находится. `/health` говорит, что процесс бота жив и база читается. Про Telegram он сегодня не говорит; сторож ждёт в нём поле «сколько секунд назад Telegram последний раз ответил боту» (W18). Переменные прокси из окружения не читаются. | `bot/core/web_server.py` · `WebAppServer.handle_health`; `scripts/bot_watchdog.py` · `probe_all`; `scripts/bot_watchdog.py` · `probe`; `scripts/bot_watchdog.py` · `read_health`; `scripts/bot_watchdog.py` · `why` |
| W3 | Адрес зеркала подписок из `SUB_MIRROR_URLS` (`sub…:2096`): Cloudflare → Caddy на exit → проброс `-L 18448` туннеля управления exit (§64) → HTTPS-вход бота `:8448` (§53). Этим же путём приложения берут подписку. Коды 521–523 от Cloudflare — exit не отвечает; 502 от Caddy — exit жив, до бота не дошёл. Путь есть сегодня, открывать нечего. К адресу добавляется метка времени: ответ из кэша CDN был бы худшим из ответов. | `systemd/nekovpn-revssh-ctl.service`, `scripts/caddy_entry_hop.py`; `scripts/bot_watchdog.py` · `probe`; `scripts/bot_watchdog.py` · `_status_hint` |
| W4 | Порт на 127.0.0.1 самого DE, который туннель DE → entry (§70) ведёт в тот же HTTPS-вход бота `:8448`; сертификат закреплён, имя `entry-hop.invalid`, как на exit (§53). Проброс `-L 127.0.0.1:18448:127.0.0.1:8448` есть в юните туннеля DE в репозитории; на серверах его ещё нет (по §70 и §71 туннель DE несёт только пробросы от entry к DE). На entry для учётки `nekovpn-de` нужны `AllowTcpForwarding yes` (по §70 там `remote`) и `PermitOpen 127.0.0.1:8448`. Установщик туннеля не занимает порт, который держит чужая программа: с `ExitOnForwardFailure` туннель тогда не встал бы вовсе. Порт на DE закрыт — туннель DE не поднят; порт открыт, а соединение оборвано — entry жив, порт бота закрыт; порт открыт, а ответа нет — бот завис. | `bot/core/web_server.py` · `WebAppServer.start_sites`; `scripts/bot_watchdog.py` · `fetch`; `scripts/bot_watchdog.py` · `_context`; `scripts/bot_watchdog.py` · `why`; `systemd/nekovpn-revssh-de.service`, `scripts/install_revssh.sh` |
| W5 | Считаются ответы этого прогона. Какие пути лежат — часть вердикта: второй упавший путь под открытым инцидентом — новость. | `scripts/bot_watchdog.py` · `verdict` |
| W6 | Ответили оба пути, и бот на Telegram не жалуется. | `scripts/bot_watchdog.py` · `verdict` |
| W7 | Ответил один: бот жив. Пути идут по тем же двум туннелям, по которым бот ходит в Telegram (exit — основной, DE — запасной, §24, §70), так что бот, скорее всего, говорит сам и его тревоги доходят. | `scripts/bot_watchdog.py` · `verdict` |
| W8 | Не ответил ни один: лежит бот или entry — или оба туннеля разом, и тогда бот жив, но выйти в Telegram ему нечем. В любом из случаев сам он об этом не напишет. | `scripts/bot_watchdog.py` · `verdict` |
| W9 | Файл состояния на DE (`state.json` в каталоге состояния юнита, 0600), запись через временный файл: по каждому пути — отвечает ли, с какого времени и почему нет; серия одинаковых вердиктов подряд; что объявлено в топике. Прогоны дальше 3 мин друг от друга серию не продолжают: после простоя DE она начинается заново. Перезагрузка DE открытый инцидент не теряет и второй раз о нём не пишет. Увиденное пишется до любых сообщений: прогон, убитый по лимиту юнита, место в серии не теряет. Нечитаемый файл — начало с чистого листа, ценой одного повторного сообщения. | `scripts/bot_watchdog.py` · `advance`; `scripts/bot_watchdog.py` · `save_state`; `scripts/bot_watchdog.py` · `load_state`; `scripts/bot_watchdog.py` · `STREAK_GAP_S` |
| W10 | Вердикт прогона не совпадает с объявленным и повторился 2 прогона подряд (около 2 мин после сбоя); для «бот отвечает» — 3 прогона. Объявленный вердикт не повторяется: ни раз в минуту, ни раз в 2 ч, как у пейджера бота (B8). | `scripts/bot_watchdog.py` · `due`; `scripts/bot_watchdog.py` · `CONFIRM_RUNS`; `scripts/bot_watchdog.py` · `CONFIRM_RUNS_OK` |
| W11 | Ничего не шлём. Пока все пути отвечают, молчит и журнал DE. | `scripts/bot_watchdog.py` · `run_once` |
| W12 | `sendMessage` в топик форума, прямо с DE в Bot API, токеном отдельного бота-сторожа: его заводит владелец, а токен основного бота с entry не уходит. Тексты: «🟡 Бот жив, путь через … лежит», «🟠 Бот жив, но Telegram не отвечает ему», «🔴 Бот не отвечает ни по одному пути», «✅ Бот снова отвечает» — по строке на путь с причиной и временем, в последнем — сколько длилось. Переход между сбоями (лёг второй путь, поднялся один из двух) — тоже одно сообщение. Токен не попадает ни в журнал, ни в текст ошибки. | `scripts/bot_watchdog.py` · `compose`; `scripts/bot_watchdog.py` · `path_lines`; `scripts/bot_watchdog.py` · `send` |
| W13 | Bot API ответил HTTP 200 и `ok: true`. На отправку 8 с по часам, а не по тайм-ауту сокета. | `scripts/bot_watchdog.py` · `send`; `scripts/bot_watchdog.py` · `bounded` |
| W14 | Объявленным становится этот вердикт; время начала инцидента остаётся для «сколько длилось». | `scripts/bot_watchdog.py` · `mark_announced` |
| W15 | Объявленное не меняется, следующий прогон попробует снова и скажет только то, что увидит сам. Поэтому сбой сети самого DE не даёт ложной тревоги: пока DE без сети, сказать нечем, а когда сеть вернулась, пути уже отвечают. В журнале DE — причина словами Telegram, без токена. | `scripts/bot_watchdog.py` · `run_once`; `scripts/bot_watchdog.py` · `due`; `scripts/bot_watchdog.py` · `send` |
| W16 | Файл настроек на DE (X13): токен бота-сторожа, группа, топик. Его приносит часть 10. Ручной файл root (`/etc/nekovpn-bot-watchdog/manual-settings.json`) главнее, когда в нём есть токен: на день, когда бот не вернётся. | `scripts/bot_watchdog.py` · `load_settings`; `scripts/bot_watchdog.py` · `usable`; `scripts/bot_watchdog.py` · `clean_settings` |
| W17 | Сторож ещё не получил токен: проверки и серии идут как обычно, вердикт остаётся необъявленным, в журнале DE — строка «сказать нечем». Получил токен — объявит то, что видит в этот момент. | `scripts/bot_watchdog.py` · `run_once` |
| W18 | Поле в `/health` бота: сколько секунд назад Bot API последний раз ответил боту (долгий опрос возвращается каждые полминуты и без сообщений). 180 с и больше на каждом ответившем пути — бот нем. Поля нет (бот старой версии) — ответ «нет». Бот считает от последнего ответа 2xx на любой свой запрос к Bot API, а пока ответов не было — от первого запроса; процесс, который в Telegram не ходил вовсе, поля не отдаёт. Отозванный токен и лежащие прокси выглядят отсюда одинаково: хорошего ответа нет. | `scripts/bot_watchdog.py` · `read_health`; `scripts/bot_watchdog.py` · `verdict`; `scripts/bot_watchdog.py` · `MUTE_AFTER_S`; `bot/core/web_server.py` · `WebAppServer.handle_health`; `bot/core/telegram_client.py` · `ok_age_s`; `bot/core/telegram_client.py` · `TelegramClient._note_success` |
| W19 | Бот отвечает нам, а в Telegram выйти не может: лежат оба его прокси, Telegram отказывает самому боту или встал его опрос. Тревоги бота в это время не доходят. Если при этом лежит и путь, строка о нём идёт в то же сообщение. | `scripts/bot_watchdog.py` · `verdict`; `scripts/bot_watchdog.py` · `compose` |
| X1 | Дашборд, «Настройки» → «Сторож бота», рядом с «Токен бота» (§54). Блок показывает, какой бот сторожит, в какой топик пишет, забрал ли сторож токен и когда он последний раз приходил за настройками. Токена и ключа в ответах нет; от отпечатка — первые восемь знаков. | `bot/core/web_server.py` · `WebAppServer.handle_admin_watchdog_get`; `bot/services/watchdog_link.py` · `WatchdogLink.status` |
| X2 | Три поля: токен бота-сторожа, топик (предложен тот, куда идут тревоги бота), отпечаток ключа сторожа. Токен страница запечатывает так же, как токен основного бота: одноразовая доля, 10 мин. Отпечаток — sha256 ключа, который установщик создал на DE: сам ключ с DE не уходит, отпечаток не секрет, его называет установщик. Токен основного бота и запрос без отпечатка страница не отправляет вовсе. | `bot/utils/token_envelope.py` · `seal`; `bot/utils/token_envelope.py` · `ChallengeStore`; `bot/core/web_server.py` · `WebAppServer.handle_admin_watchdog_challenge`; `scripts/bot_watchdog.py` · `fingerprint`; `scripts/install_bot_watchdog.sh` |
| X3 | Запечатанный токен открывается один раз. Дальше по порядку: формат; id бота не равен id основного (токен основного бота с entry не уходит); отпечаток — 64 знака или уже заданный; у бота есть форум-группа; топик — число или пусто; getMe через прокси бота, как при смене токена основного бота; пробное сообщение этим токеном в топик — бот-сторож добавлен в группу и может туда писать. Одна проверка за раз. | `bot/core/web_server.py` · `WebAppServer.handle_admin_watchdog_apply`; `bot/services/watchdog_link.py` · `WatchdogLink.apply`; `bot/services/watchdog_link.py` · `post_test`; `bot/services/bot_token.py` · `check_token` |
| X4 | Причина словами — в блоке: «это токен основного бота», «бот-сторож не смог написать в топик» с ответом Telegram, «до Telegram не достучаться». Не сохраняется ничего: прежние настройки и ждущий токен остаются как были. | `bot/services/watchdog_link.py` · `WatchdogLink.apply` |
| X5 | Группа, топик, имя бота-сторожа, отпечаток и номер версии — в `app_settings` (ключ `watchdog_link`); строка в журнале действий админа. Сам токен — только в памяти процесса бота: в настройках, журнале и логах его нет, на диск entry и в бэкап он не попадает. Сторож не забрал его за 15 мин или бот перезапустился — токен забыт, блок просит ввести снова. | `bot/services/watchdog_link.py` · `WatchdogLink.apply`; `bot/services/watchdog_link.py` · `PENDING_TTL_S` |
| X6 | В каждом прогоне, только по пути DE (W4): он идёт внутри ssh-туннеля и по закреплённому сертификату, а путь exit проходит через Cloudflare, который видит содержимое. Ключ сторожа — в заголовке `Authorization`, не в адресе (§65). Сторож называет номер версии, который у него уже есть. Настройки не спрашиваются, пока этот путь не ответил на `/health`, и вовсе не спрашиваются при ручном файле. Конфиг сторожа не примет путь настроек без закреплённого сертификата. Пока отпечаток в дашборде не задан, бот отвечает 404, и сторож молчит. | `bot/core/web_server.py` · `WebAppServer.handle_watchdog_settings`; `scripts/bot_watchdog.py` · `ask_settings`; `scripts/bot_watchdog.py` · `pull_settings`; `scripts/bot_watchdog.py` · `read_key`; `scripts/bot_watchdog.py` · `parse_config` |
| X7 | sha256 присланного ключа равен отпечатку из X2, сравнение в постоянное время; ключ читается только из заголовка `Authorization: NekoWatchdog …`. И у запроса нет заголовков, которые ставит прокси (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `CF-Connecting-IP`, `CF-Ray`, `Via`): через Caddy и Cloudflare настройки не отдаются никому. | `bot/core/web_server.py` · `WebAppServer.handle_watchdog_settings`; `bot/services/watchdog_link.py` · `WatchdogLink.handout`; `bot/services/watchdog_link.py` · `PROXY_HEADERS`; `bot/services/watchdog_link.py` · `fingerprint_of` |
| X8 | Отпечаток не задан — 404 теми же словами, что у несуществующего адреса. Ключ не тот, его нет или запрос пришёл через прокси — 403; такой запрос сторожем не считается. | `bot/services/watchdog_link.py` · `WatchdogLink.handout` |
| X9 | Время последнего запроса с верным ключом, в памяти бота; его показывает блок (X1): «на связи N с назад» или «не выходил на связь N мин». Так видно, жив ли сам сторож. Тревоги об этом нет. | `bot/services/watchdog_link.py` · `WatchdogLink.handout`; `bot/services/watchdog_link.py` · `WatchdogLink.status` |
| X10 | Номер версии у бота больше того, что назвал сторож, и токен этой версии ещё ждёт. Версия не уходит без своего токена: если токен уже забыт, сторожу отвечают его же номером, и блок просит ввести токен снова. | `bot/services/watchdog_link.py` · `WatchdogLink.handout` |
| X11 | Только номер версии: сторож работает со своим файлом. | `bot/services/watchdog_link.py` · `WatchdogLink.handout` |
| X12 | Номер версии, группа, топик и токен; ответ не кэшируется. Потерянный ответ ничего не стоит: до X14 токен отдаётся снова. | `bot/services/watchdog_link.py` · `WatchdogLink.handout` |
| X13 | Файл настроек на DE, читать его может только сторож: токен, группа, топик, версия; запись через временный файл. С ним сторож пишет и тогда, когда бот лежит. Получив новую версию, сторож один раз пишет в топик «🛡 Сторож бота подключён» с состоянием путей: видно, что он дошёл до Telegram с DE. | `scripts/bot_watchdog.py` · `pull_settings`; `scripts/bot_watchdog.py` · `clean_settings`; `scripts/bot_watchdog.py` · `hello` |
| X14 | В том же прогоне сторож повторяет запрос уже с новой версией: бот стирает токен из памяти и ставит в запись «забран» с временем. Назвать версию сторож может, только получив её целиком, поэтому отметка ставится и тогда, когда бот между выдачей и ответом перезапустился. Сторож, который позже снова спрашивает с меньшей версией, потерял свой файл: отметка снимается, блок просит токен снова. | `scripts/bot_watchdog.py` · `pull_settings`; `bot/services/watchdog_link.py` · `WatchdogLink.handout` |
| U1 | Таймер `nekovpn-user-sync` (systemd, раз в минуту, root на exit; ставит `scripts/install_user_sync.sh`) запускает копию скрипта с командой `sync`. Один прогон за раз: второй, застав замок, выходит (§87). | `scripts/xray_user_sync.py` · `main` |
| U2 | По каждому входу Shadowsocks-2022 сначала спрашиваем работающий xray (`xray api inbounduser`), потом базу панели: включён ли ключ, читаем последним, перед самым добавлением. Пускать xray должен тех, кого панель кладёт в его конфиг: привязан к входу, включён, не на квоте, не просрочен. База открывается только на чтение и там, откуда её берёт контейнер панели: по постоянному пути после переезда панели читался бы старый файл. `bin/config.json` не годится: панель пишет его при старте xray, а не при правке. | `scripts/xray_user_sync.py` · `Sync.look`; `scripts/xray_user_sync.py` · `Xray.users`; `scripts/xray_user_sync.py` · `Xray.database`; `scripts/xray_user_sync.py` · `wanted`; `scripts/xray_user_sync.py` · `WANTED_SQL` |
| U3 | Ответили docker, xray и база. Вход, которого xray не знает, — ошибка, а не пустой вход. | `scripts/xray_user_sync.py` · `Xray.call`; `scripts/xray_user_sync.py` · `Trouble` |
| U4 | Никого не добавляем и не убираем. В файл состояния — причина; время последнего удачного взгляда и список потерянных остаются прежними. | `scripts/xray_user_sync.py` · `Sync.sync` |
| U5 | В панели включён, а xray его не пускает. Обратный случай (в панели удалён или выключен, а xray пускает) только считается, имена показывает `status --names`: скрипт не убирает никого, кроме тех, кого сам добавил. Так остаётся клиент, которого удалили на странице панели: она вынимает его из работающего xray только на последнем из его входов. Бот удаляет со всех. | `scripts/xray_user_sync.py` · `Sync.look`; `scripts/xray_user_sync.py` · `Sync.status` |
| U6 | Список потерянных пуст. | `scripts/xray_user_sync.py` · `Sync.sync` |
| U7 | При каждой правке панель на мгновение вынимает человека из xray, а истёкший ключ сначала убирает из xray и только потом пишет это в базу. Поэтому одного взгляда мало. | `scripts/xray_user_sync.py` · `Sync.bring_back`; `scripts/xray_user_sync.py` · `SETTLE_S` |
| U8 | Возвращаем только тех, кого не было оба раза. Кто пропал между взглядами, ждёт следующей минуты. | `scripts/xray_user_sync.py` · `Sync.bring_back` |
| U9 | `xray api adu`, один вызов на вход; имена и ключи идут через stdin, не в командной строке. Перезапуска нет, чужие соединения не рвутся. Пустой или короткий ключ не отправляем: xray его принимает и показывает в списке, но после этого не пускает никого нового. Такой человек остаётся потерянным. | `scripts/xray_user_sync.py` · `Xray.add`; `scripts/xray_user_sync.py` · `key_fits` |
| U10 | Ключ выключили или сменили, пока его добавляли, — убираем обратно (`xray api rmu`); новый ключ добавит следующий прогон. Больше скрипт не убирает никого. | `scripts/xray_user_sync.py` · `Sync.bring_back`; `scripts/xray_user_sync.py` · `Xray.remove` |
| U11 | Ещё один взгляд, как U2. | `scripts/xray_user_sync.py` · `Sync.sync` |
| U12 | Вместо имени — метка: `n` и 12 знаков sha256. Время первого промаха переживает следующие прогоны: по нему скрипт проверки видит, что сверка не справляется. | `scripts/xray_user_sync.py` · `Sync.sync`; `scripts/xray_user_sync.py` · `label_for` |
| U13 | `/var/lib/nekovpn-user-sync/state.json`, читает только root. Имён и ключей в нём и в журнале нет. `nekovpn-user-sync status` показывает то же сейчас, `--names` — имена. | `scripts/xray_user_sync.py` · `save_state`; `scripts/xray_user_sync.py` · `Sync.status` |
| U14 | Слой C скрипта проверки (C2) сам сравнивает xray с базой панели, по всем входам, тоже дважды с паузой 5 с. Правило «кто должен быть внутри» — то же, что в U2, тест держит их равными. xray, который не отвечает, спрашивается один раз: каждый вопрос тогда стоит 3 с, а у всего слоя C их 45. С exit уходят только числа. Раньше сравнение шло с `bin/config.json` и 2–4 декабря 2026 ничего не показало: 79 человек 44 часа без stls. | `scripts/protocol_healthcheck.py` · `users_lost`; `scripts/protocol_healthcheck.py` · `panel_users`; `scripts/protocol_healthcheck.py` · `unfit_keys`; `scripts/protocol_healthcheck.py` · `user_sync_facts`; `scripts/protocol_healthcheck.py` · `collect_layer_c` |
| U15 | Хоть на одном входе. Вход, про который xray не ответил, не «чистый»: ключ попадает в «не смог посмотреть», и открытая тревога не закрывается. | `scripts/protocol_healthcheck.py` · `exit_users_verdict` |
| U16 | Находки `exit_users:lost` нет. | `scripts/protocol_healthcheck.py` · `exit_users_verdict` |
| U17 | Живая сверка сама вернёт выпавших из Shadowsocks: ей даётся 3 минуты с первого промаха. Остальные входы она не чинит, о них — сразу. | `scripts/protocol_healthcheck.py` · `exit_users_verdict`; `scripts/protocol_healthcheck.py` · `USERS_LOST_MIN_S` |
| U18 | `exit_users:lost`, critical: «xray на exit не пускает людей, включённых в панели: ‹вход› N из M». Следующая команда — перезапуск xray через панель: он возвращает всех, связь у всех прерывается на пару секунд. Но если в базе панели есть пустой или короткий ключ Shadowsocks — «НЕ перезапускать xray»: с таким ключом он не запустится ни для кого. | `scripts/protocol_healthcheck.py` · `exit_users_verdict`; `scripts/protocol_healthcheck.py` · `restart_next`; `scripts/protocol_healthcheck.py` · `RESTART_XRAY` |
| U19 | Время последнего удачного взгляда в файле состояния (U13), по часам exit. Файла нет — сверку не ставили или сняли (`install_user_sync.sh --disable`). Ответ (`alive`, `silent`, `absent`) идёт и в отчёт: его читает месячное продление ([10](10-traffic-accounting.md), B31). | `scripts/protocol_healthcheck.py` · `user_sync_state`; `scripts/protocol_healthcheck.py` · `USER_SYNC_MAX_AGE_S` |
| U20 | Находки `exit_users:sync` нет. | `scripts/protocol_healthcheck.py` · `exit_users_verdict` |
| U21 | `exit_users:sync`, warn: пока все на месте, но следующая правка в панели оставит человека без stls. | `scripts/protocol_healthcheck.py` · `exit_users_verdict` |
| U22 | Как любая находка скрипта проверки: critical — в Telegram, warn — только в дашборде. | `bot/services/alert_manager.py` · `check_healthcheck` |
| S1 | Таймер `nekovpn-de-backup-push` (systemd, раз в 5 минут, root на exit; ставит `scripts/install_de_backup.sh --role exit`). Один прогон за раз: второй, застав замок, выходит (§71). | `scripts/de_backup_push.py` · `main` |
| S2 | Метод и ключ сервера — из настроек входа панели на порту 8444, где кончается stls; люди — все, кого панель кладёт в конфиг xray: привязан к входу, включён, не на квоте, не просрочен. Правило то же, что в U2, тест держит их равными. База открывается только на чтение и там, откуда её берёт контейнер панели. `bin/config.json` не годится: панель пишет его при старте xray, а не при правке, и новый человек попадал на DE только после перезапуска. | `scripts/de_backup_push.py` · `people`; `scripts/de_backup_push.py` · `WANTED_SQL`; `scripts/de_backup_push.py` · `database` |
| S3 | На порту 8444 включён один вход Shadowsocks-2022, и на нём есть хоть один человек с годным ключом. Пустой список не шлём никогда: он выгнал бы с DE всех. | `scripts/de_backup_push.py` · `people`; `scripts/de_backup_push.py` · `Trouble` |
| S4 | DE продолжает пускать тех, кого пускал. Прогон кончается ошибкой: причина — в журнале и в файле состояния. | `scripts/de_backup_push.py` · `push` |
| S5 | Ровно 16 байт (`aes-128`) или 32 (`aes-256`) в base64. | `scripts/de_backup_push.py` · `fits` |
| S6 | Из-за одного негодного ключа DE отвергает весь список, поэтому такой ключ не уходит. Сколько людей пропущено, пишем в журнал; кто они, скажет `nekovpn-de-backup-push status --names`. | `scripts/de_backup_push.py` · `people`; `scripts/de_backup_push.py` · `status` |
| S7 | Метка — `n` и 12 знаков sha256 от имени в панели, как в U12: имена и почты людей на DE не попадают, и ни одно имя не может оказаться таким, что DE отвергнет список. Порядок всегда один и тот же: другой порядок — это перезапуск запасного входа. | `scripts/de_backup_push.py` · `label_for`; `scripts/de_backup_push.py` · `people` |
| S8 | Настройки ssh — `/etc/nekovpn-de-backup/ssh_config` на exit: адрес DE записан только там, ключ узла DE закреплён рядом. Переезд DE — это `install_de_backup.sh --role exit --de ‹новый адрес›`. Список идёт через stdin. | `scripts/de_backup_push.py` · `send` |
| S9 | DE пускает этот ключ только с адреса exit (`from=` в `authorized_keys`) и запускает по нему одну команду — приём списка. У exit новый адрес — `from=` надо поменять, иначе «Permission denied», как 19.12.2026. | `scripts/de_backup_push.py` · `send` |
| S10 | Метод, ключ сервера, 1–5000 человек, у каждого годный ключ и своё имя. Одна ошибка — отказ всему списку: `refused: ‹причина›`, без имён и ключей. | `scripts/de_backup_apply.py` · `read_list` |
| S11 | От exit приходят только люди и ключи. Вход на 127.0.0.1:18444, выходы и запреты записаны в самом скрипте: порты служб DE, частные адреса, BitTorrent. Публичные адреса DE тоже под запретом: файрвол DE не видит соединений узла с самим собой. Запрет стоит на адресе, по которому xray соединяется, поэтому имя, указывающее на DE, его не обходит. Адреса скрипт спрашивает у самого узла, поэтому переезд DE запрета не портит. | `scripts/de_backup_apply.py` · `spare_config`; `scripts/de_backup_apply.py` · `own_addresses` |
| S12, S13 | Сравнение с тем, что лежит в `/etc/nekovpn-de-backup/config.json`. Перезапуск рвёт соединения тех, кто сейчас идёт через DE, поэтому без перемен его нет. Вход, который не принимает соединений, перезапускается и без перемен: рвать там нечего. | `scripts/de_backup_apply.py` · `main` |
| S14 | `xray run -test` на новом файле, до замены. | `scripts/de_backup_apply.py` · `main` |
| S15 | Файл подменяется целиком, затем `systemctl restart nekovpn-de-backup`. | `scripts/de_backup_apply.py` · `main` |
| S16 | Порт 18444 на самом DE принял соединение, после перезапуска — за 10 с. Состоянию юнита верить нельзя: systemd зовёт работающим и тот процесс, который падает сразу после старта. | `scripts/de_backup_apply.py` · `listens` |
| S17 | Ответ DE: `installed N clients` или `unchanged, N clients`, затем `backup active`. | `scripts/de_backup_push.py` · `push` |
| S18 | `/var/lib/nekovpn-de-backup/state.json` на exit, читает только root: когда был последний прогон, когда DE последний раз принял список, сколько людей ушло и пропущено, последняя ошибка. Имён и ключей нет. | `scripts/de_backup_push.py` · `save_state` |
| S19 | Слой C скрипта проверки (C2) присылает с exit возраст последней удачной отправки и ошибку, по часам exit. | `scripts/protocol_healthcheck.py` · `spare_push_facts` |
| S20 | Время простоя самого exit не считается: отправка молчит не дольше, чем exit включён. Файла нет — отправку не ставили или сняли (`install_de_backup.sh --role exit --disable`). Файл не прочитался — это находка, а не «всё хорошо». | `scripts/protocol_healthcheck.py` · `exit_spare_verdict`; `scripts/protocol_healthcheck.py` · `SPARE_MAX_AGE_S` |
| S21 | Находки `exit_spare:push` нет. | `scripts/protocol_healthcheck.py` · `exit_spare_verdict` |
| S22 | `exit_spare:push`, critical: сейчас никому не мешает, но другого запаса у stls нет, и до дня, когда exit ляжет, об этом больше никто не скажет. С 21 декабря 2026 отправка молча падала, и нашли это через пять дней. В тексте — последняя ошибка и что делать. | `scripts/protocol_healthcheck.py` · `exit_spare_verdict` |
| S23 | Как любая критичная находка — в Telegram, но без повторов раз в 2 часа: в находке стоит `repeat: false`. «Восстановилось» придёт. | `bot/services/alert_manager.py` · `check_healthcheck` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/unit/test_health_checker.py::TestRowsWritten` |
| A2 | `tests/unit/test_health_checker.py::TestProbeSetByConfig`; `tests/integration/test_probe_signals.py::TestProber::test_reserve_joins_where_configured`; `tests/integration/test_ssh_probe.py::TestProbeSet` |
| A3 | `tests/integration/test_protocols_fingerprints.py::TestOptionalSidecar`; `tests/integration/test_probe_signals.py::TestProber::test_reserve_without_a_sidecar_inbound_writes_nothing` |
| A4 | `tests/integration/test_protocols_fingerprints.py::TestOptionalSidecar::test_a_sidecar_that_does_not_answer_writes_nothing` |
| A5 | `tests/integration/test_probe_signals.py::TestProber::test_a_slow_path_is_not_read_as_degraded`; `tests/integration/test_probe_signals.py::TestProber::test_a_hanging_target_costs_its_own_budget_only`; `tests/integration/test_probe_signals.py::TestSharedRules::test_the_targets_all_pass_through_a_foreign_exit` |
| A6 | `tests/unit/test_health_checker.py::TestRowsWritten` |
| A7 | `tests/integration/test_probe_signals.py::TestProber::test_bulk_probe_is_written_apart`; `tests/integration/test_probe_signals.py::TestProber::test_a_short_body_is_partial`; `tests/integration/test_probe_signals.py::TestProber::test_a_freeze_after_the_first_kilobytes_is_partial` |
| A8 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_unreadable_db_is_silent_not_crashing`; `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_a_failed_read_is_not_a_recovery` |
| A9 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_stale_rows_report_a_dead_probe_pipeline`; `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_empty_table_reports_a_dead_probe_pipeline` |
| A10 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_stale_rows_report_a_dead_probe_pipeline`; `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_stale_probes_are_not_a_recovery` |
| A11 | `tests/integration/test_probe_signals.py::TestSharedRules` |
| A12 | `tests/integration/test_probe_signals.py::TestSharedRules::test_operator_disabled`; `tests/integration/test_probe_signals.py::TestSharedRules::test_off_is_what_the_cascade_editor_shows` |
| A13 | `tests/integration/test_probe_signals.py::TestPager::test_a_disabled_protocol_is_not_paged`; `tests/integration/test_probe_signals.py::TestPager::test_an_opt_in_protocol_nobody_switched_on_is_not_paged`; `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_a_switched_off_protocol_heals`; `tests/integration/test_alert_no_verdict.py::TestQuietClose` |
| A14 | `tests/integration/test_probe_signals.py::TestPager::test_a_switched_off_protocol_that_answers_rules_out_all_dark`; `tests/integration/test_probe_signals.py::TestPager::test_switched_off_and_dark_too_is_all_dark`; `tests/integration/test_probe_signals.py::TestPager::test_exit_down_is_all_dark_even_with_the_reserve_alive`; `tests/integration/test_ssh_probe.py::TestPager::test_exit_down_is_one_incident_even_with_ssh_alive` |
| A15 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_sidecar_outage_pages_once_not_four_times`; `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_every_protocol_dark_is_not_a_recovery` |
| A16 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck` |
| A17 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_fires_on_three_consecutive_zero_ok_runs`; `tests/integration/test_alert_protocol_down.py::TestProtocolDownCheck::test_multiple_dead_protocols_each_get_a_key`; `tests/integration/test_probe_signals.py::TestPager::test_the_reserve_pages_as_the_reserve`; `tests/integration/test_probe_signals.py::TestPager::test_every_alert_carries_every_protocol`; `tests/integration/test_ssh_probe.py::TestPager::test_a_dark_ssh_path_pages_as_itself` |
| A18 | `tests/integration/test_alert_protocol_down.py::TestProtocolDegraded`; `tests/integration/test_ssh_probe.py::TestPager::test_a_degraded_ssh_path_warns_as_itself` |
| A19 | `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_a_thin_window_is_not_a_recovery`; `tests/integration/test_ssh_probe.py::TestPager::test_a_thin_ssh_window_has_no_verdict` |
| A20 | `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_a_real_recovery_is_still_posted`; `tests/integration/test_ssh_probe.py::TestPager::test_an_answering_ssh_path_heals` |
| A21 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownReachesTelegram::test_fires_to_the_forum_topic_after_min_cycles` |
| A22 | `tests/integration/test_alert_no_verdict.py::TestProtocolDownRepeats` |
| A23 | `tests/integration/test_alert_no_verdict.py::TestProtocolDownRepeats::test_a_protocol_demoted_for_everyone_is_said_once`; `tests/integration/test_alert_no_verdict.py::TestProtocolDownRepeats::test_a_protocol_users_get_first_still_repeats` |
| B1 | `tests/integration/test_alert_state.py::TestStateSurvivesARestart`; `tests/integration/test_alert_state.py::TestAlertStateRetention` |
| B2 | `tests/integration/test_alert_state.py::TestSingleCheckStreak::test_a_crashing_check_says_nothing`; `tests/integration/test_backup_alert.py::TestCheck` |
| B3 | `tests/integration/test_alert_state.py::TestSingleCheckStreak` |
| B4 | `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict`; `tests/integration/test_alert_no_verdict.py::TestOrphans` |
| B5 | `tests/integration/test_alert_no_verdict.py::TestProbesWithoutAVerdict::test_stale_probes_are_not_a_recovery`; `tests/integration/test_alert_no_verdict.py::TestOrphans::test_not_while_a_check_raises` |
| B6 | `tests/integration/test_alert_state.py::TestRecovery::test_posted_after_the_quiet_ticks_only`; `tests/integration/test_alert_state.py::TestRecovery::test_a_blip_restarts_the_quiet_count` |
| B7 | `tests/integration/test_alert_state.py::TestRecovery`; `tests/integration/test_alert_no_verdict.py::TestCooldownScope`; `tests/integration/test_alert_no_verdict.py::TestQuietClose`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_a_drop_older_than_its_history_closes_with_a_note` |
| B8 | `tests/integration/test_alert_state.py::TestSingleCheckStreak::test_two_failures_hours_apart_are_not_two_in_a_row`; `tests/integration/test_alert_state.py::TestStateSurvivesARestart::test_no_second_page_after_a_restart`; `tests/integration/test_exit_reach.py::TestRepeat` |
| B9 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownReachesTelegram::test_fires_to_the_forum_topic_after_min_cycles` |
| B10 | `tests/integration/test_alert_no_verdict.py::TestCooldownScope::test_a_flapping_dpi_bucket_does_not_page_on_every_flap` |
| B11 | `tests/integration/test_ssh_probe.py::TestWhereTheAlertGoes`; `tests/integration/test_hsfail_users.py::TestTheManager::test_users_failures_stay_on_the_dashboard_with_no_agent` |
| B12 | `tests/e2e/test_dashboard_playwright.py::TestAlertAck` |
| B13 | `tests/integration/test_alert_protocol_down.py::TestProtocolDownReachesTelegram::test_fires_to_the_forum_topic_after_min_cycles`; `tests/unit/test_alert_protocol_agent_hook.py::TestFollowUpGoesWhereTheAlertWent::test_forum_send_returning_none_falls_back_to_pm_for_criticals` |
| B14 | `tests/integration/test_alert_state.py::TestStateSurvivesARestart::test_an_ack_survives_a_restart`; `tests/integration/test_alert_no_verdict.py::TestCooldownScope::test_an_ack_ends_with_the_recovery` |
| B15 | `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolDownKicksAgent::test_every_protocol_down_key_kicks_the_agent`; `tests/unit/test_alert_protocol_agent_hook.py::TestDpiFollowUpUnchanged` |
| B16 | `tests/integration/test_alert_state.py::TestOneAgentTurnPerTick`; `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolKickIsOffThread`; `tests/integration/test_alert_no_verdict.py::TestReporterKeys::test_the_reporter_keys_start_no_agent_turn` |
| B17 | `tests/unit/test_alert_dpi_agent_async.py::TestAsnUserGate`; `tests/unit/test_alert_dpi_agent_async.py::TestDpiSlotPool`; `tests/unit/test_alert_dpi_agent_async.py::TestDpiPerKeyDedupe`; `tests/unit/test_alert_protocol_agent_hook.py::TestDpiFollowUpUnchanged::test_dpi_stays_dashboard_only` |
| B18 | `tests/integration/test_hsfail_users.py::TestTheManager::test_users_failures_stay_on_the_dashboard_with_no_agent`; `tests/integration/test_hsfail_users.py::TestTheManager::test_probing_kicks_the_agent_but_not_during_a_jam` |
| B19 | `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolDownKicksAgent::test_prompt_pins_the_healthcheck_script`; `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolDownKicksAgent::test_budget_is_capped_at_five_minutes`; `tests/unit/test_hermes_client.py::TestAsk`; `tests/unit/test_agent_factory.py::TestBackendSelection` |
| B20 | `tests/unit/test_alert_protocol_agent_hook.py::TestAgentFailureIsContained` |
| B21 | `tests/integration/test_alert_state.py::TestOneAgentTurnPerTick::test_silence_is_posted_where_the_alert_went`; `tests/integration/test_alert_state.py::TestOneAgentTurnPerTick::test_no_silence_note_for_a_dashboard_only_alert` |
| B22 | `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolDownKicksAgent::test_reply_is_posted_to_the_alert_topic`; `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolDownKicksAgent::test_reply_is_stored_for_the_dashboard`; `tests/unit/test_alert_protocol_agent_hook.py::TestProtocolDownKicksAgent::test_long_reply_is_cut_without_a_broken_entity` |
| B23 | `tests/integration/test_adviser.py::TestActionParsing`; `tests/integration/test_adviser.py::TestActionButtonUnderTheDiagnosis` |
| B24 | `tests/integration/test_adviser.py::TestActionHandler`; `tests/integration/test_adviser.py::TestActionExecution` |
| B25 | `tests/unit/test_admin_protocols_cmd.py::TestProtocolLines`; `tests/unit/test_admin_protocols_cmd.py::TestDelivery`; `tests/integration/test_exit_reach.py::TestThroughTheTick::test_the_protocols_card_carries_it` |
| C1 | `tests/integration/test_adviser.py::TestInstaller`; `tests/unit/test_protocol_healthcheck.py::TestRendering::test_main_json_mode_prints_report_and_returns_exit_code` |
| C2 | `tests/unit/test_protocol_healthcheck.py::TestFailedLayers`; `tests/unit/test_protocol_healthcheck.py::TestLayerBFailed`; `tests/unit/test_protocol_healthcheck.py::TestExitJsonParser` |
| C3 | `tests/integration/test_entry_tunnel_watch.py::TestReaders`; `tests/integration/test_entry_tunnel_watch.py::TestCollector`; `tests/integration/test_entry_tunnel_watch.py::TestFindings` |
| C4 | `tests/unit/test_protocol_healthcheck.py::TestExitCodes`; `tests/unit/test_protocol_healthcheck.py::TestRealityDark`; `tests/unit/test_protocol_healthcheck.py::TestSwitchedOff`; `tests/integration/test_adviser.py::TestFindings`; `tests/integration/test_entry_tunnel_watch.py::TestReport`; `tests/integration/test_entry_udp_relay.py::TestGaps`; `tests/unit/test_healthcheck_exit_guard.py::TestFindings`; `tests/unit/test_healthcheck_certs.py::TestTheReport`; `tests/unit/test_healthcheck_certs.py::TestEntryTls`; `tests/unit/test_healthcheck_certs.py::TestExitTls`; `tests/unit/test_healthcheck_certs.py::TestAcmePaths`; `tests/unit/test_healthcheck_certs.py::TestCertProblem`; `tests/unit/test_healthcheck_certs.py::TestExitFront` |
| C5 | `tests/integration/test_adviser.py::TestFindings::test_post_sends_the_report_without_the_raw_layers`; `tests/integration/test_adviser.py::TestReportEndpoint::test_stores_the_report` |
| C6 | `tests/integration/test_adviser.py::TestReportEndpoint::test_gates`; `tests/integration/test_adviser.py::TestReportEndpoint::test_a_big_body_without_a_length_is_refused_after_the_read` |
| C7 | `tests/integration/test_adviser.py::TestReportEndpoint::test_gates` |
| C8 | `tests/integration/test_adviser.py::TestReportEndpoint::test_stores_the_report`; `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_retention_keeps_the_newest_report` |
| C9 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_failed_read_judges_nothing` |
| C10 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_no_timer_no_alerts` |
| C11 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_no_timer_no_alerts` |
| C12 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_stale_report_is_not_trusted` |
| C13 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_stale_report_is_not_trusted`; `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_stale_report_is_no_recovery` |
| C14 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_one_blind_run_is_not_a_pattern` |
| C15 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_three_blind_runs_page_whatever_the_exit_code` |
| C16 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_findings_become_alerts`; `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_layer_that_could_not_look_keeps_its_findings`; `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_key_the_run_could_not_look_at_keeps_its_alert`; `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_cleared_finding_is_posted_as_recovered`; `tests/integration/test_entry_tunnel_watch.py::TestTheBot`; `tests/integration/test_entry_udp_relay.py::TestTheBot`; `tests/integration/test_healthcheck_certs.py::TestEntryFindingsInTheBot` |
| C17 | `tests/integration/test_hsfail_users.py::TestTheJam`; `tests/integration/test_dpi_monitor.py::TestTunnelJam::test_the_watchdogs_own_alert_freezes_it` |
| C18 | `tests/integration/test_exit_reach.py::TestTargets`; `tests/integration/test_exit_reach.py::TestParseTransits`; `tests/integration/test_exit_reach.py::TestThroughTheTick::test_the_check` |
| C19 | `tests/integration/test_exit_reach.py::TestThroughTheTick::test_nothing_to_watch_opens_no_socket` |
| C20 | `tests/integration/test_exit_reach.py::TestThroughTheTick::test_nothing_to_watch_opens_no_socket` |
| C21 | `tests/integration/test_exit_reach.py::TestProbe`; `tests/integration/test_exit_reach.py::TestProxyHeader` |
| C22 | `tests/integration/test_exit_reach.py::TestReachLine`; `tests/integration/test_exit_reach.py::TestRecordLogsChanges` |
| C23 | `tests/integration/test_exit_reach.py::TestVerdict`; `tests/integration/test_exit_reach.py::TestThroughTheTick::test_no_report_and_a_dead_transit_reads_as_exit_down` |
| C24 | `tests/integration/test_exit_reach.py::TestThroughTheTick::test_pages_once_then_posts_the_recovery`; `tests/integration/test_exit_reach.py::TestThroughTheTick::test_a_restart_does_not_page_again`; `tests/integration/test_exit_reach.py::TestRepeat` |
| C25 | `tests/integration/test_healthcheck_certs.py::TestTheUsersAddress`; `tests/integration/test_healthcheck_certs.py::TestExitHelpers`; `tests/integration/test_healthcheck_certs.py::TestLayerCOnExit` |
| C26 | `tests/unit/test_healthcheck_certs.py::TestFreshConfig`; `tests/unit/test_healthcheck_certs.py::TestParseFreshOutput`; `tests/unit/test_healthcheck_certs.py::TestCollectHy2Fresh` |
| C27 | `tests/integration/test_entry_front_silent.py::TestReader`; `tests/integration/test_entry_front_silent.py::TestCollector`; `tests/integration/test_entry_front_silent.py::TestVerdict`; `tests/integration/test_entry_front_silent.py::TestTheBot` |
| C28 | `tests/integration/test_ru_reach.py::TestTargets`; `tests/integration/test_ru_reach.py::TestSummary`; `tests/integration/test_ru_reach.py::TestCollector`; `tests/integration/test_ru_reach.py::TestVerdict`; `tests/integration/test_ru_reach.py::TestTheBot` |
| C34 | `tests/integration/test_wait_front_watch.py::TestTheFirstLine`; `tests/integration/test_wait_front_watch.py::TestAnOrdinaryClient`; `tests/integration/test_wait_front_watch.py::TestCollector`; `tests/integration/test_wait_front_watch.py::TestVerdict`; `tests/integration/test_wait_front_watch.py::test_the_bot_pages_it` |
| D1 | `tests/integration/test_dpi_monitor.py::TestSettingsAndScheduling` |
| D2 | `tests/integration/test_dpi_monitor.py::TestGuards::test_disabled_flag_skips_evaluation_and_leaves_state_untouched`; `tests/integration/test_dpi_monitor.py::TestGuards::test_env_default_applies_only_when_the_setting_is_unset` |
| D3 | `tests/integration/test_dpi_monitor.py::TestGuards::test_disabled_flag_skips_evaluation_and_leaves_state_untouched`; `tests/integration/test_dpi_monitor.py::TestPersistenceSafety::test_unreadable_settings_skip_the_run_and_keep_every_demotion` |
| D4 | `tests/integration/test_dpi_monitor.py::TestProbeDark`; `tests/integration/test_dpi_monitor.py::TestProbeDegraded`; `tests/integration/test_dpi_monitor.py::TestProbeBulk`; `tests/integration/test_probe_signals.py::TestMonitor` |
| D5 | `tests/integration/test_demotion_acts.py::TestSlowProbesNormalUsers`; `tests/integration/test_demotion_acts.py::TestVetoReview` |
| D6 | `tests/integration/test_demotion_acts.py::TestSlowProbesNormalUsers` |
| D7 | `tests/integration/test_client_dark.py::TestR6Collector`; `tests/integration/test_demotion_acts.py::TestClientsAcrossNetworks` |
| D8 | `tests/integration/test_dpi_monitor.py::TestRealityAsn`; `tests/integration/test_dpi_monitor.py::TestUdpStorm`; `tests/integration/test_dpi_monitor.py::TestUserReports` |
| D9 | `tests/integration/test_dpi_monitor.py::TestCollectorFailure`; `tests/integration/test_dpi_monitor.py::TestTunnelJam`; `tests/integration/test_dpi_monitor.py::TestProbeDark::test_stale_probes_skip_probe_rules_but_reality_asn_still_works` |
| D10 | `tests/integration/test_dpi_monitor.py::TestCollectorFailure::test_evaluate_freezes_unknown_rules_both_ways`; `tests/integration/test_dpi_monitor.py::TestProbeDark::test_stale_probes_freeze_an_existing_probe_demotion` |
| D11 | `tests/integration/test_dpi_monitor.py::TestPersistenceSafety::test_unreadable_settings_skip_the_run_and_keep_every_demotion` |
| D12 | `tests/integration/test_dpi_monitor.py::TestProbeDark::test_all_dark_is_an_upstream_outage_nothing_moves`; `tests/integration/test_dpi_monitor.py::TestProbeDark::test_all_dark_with_a_single_measured_protocol_is_a_real_outage` |
| D13 | `tests/integration/test_dpi_monitor.py::TestHysteresis::test_all_dark_freezes_streaks_instead_of_resetting_them` |
| D14 | `tests/integration/test_dpi_monitor.py::TestHysteresis`; `tests/integration/test_probe_signals.py::TestMonitor::test_no_window_means_no_good_evaluation` |
| D15 | `tests/integration/test_dpi_monitor.py::TestHysteresis::test_two_bad_then_six_good_end_to_end`; `tests/integration/test_dpi_monitor.py::TestHysteresis::test_min_gap_between_changes_of_one_target` |
| D16 | `tests/integration/test_dpi_monitor.py::TestProbeDark::test_two_dark_protocols_are_demoted_in_one_run_third_waits`; `tests/integration/test_dpi_monitor.py::TestProbeDegraded::test_dark_outranks_degraded_outranks_reality_asn_under_the_cap` |
| D17 | `tests/integration/test_demotion_acts.py::TestBackoff`; `tests/integration/test_dpi_monitor.py::TestHysteresis::test_a_probe_demotion_is_not_restored_by_quiet_asn_rules` |
| D18 | `tests/integration/test_dpi_monitor.py::TestHysteresis::test_restores_have_a_cap_of_their_own`; `tests/integration/test_dpi_monitor.py::TestHysteresis::test_two_bad_then_six_good_end_to_end` |
| D19 | `tests/integration/test_dpi_monitor.py::TestPersistenceSafety::test_a_failed_cascade_auto_write_aborts_before_audit_and_message`; `tests/integration/test_dpi_monitor.py::TestPersistenceSafety::test_a_failed_streak_write_after_a_saved_cascade_auto_still_announces`; `tests/integration/test_dpi_monitor.py::TestGuards::test_persisted_json_shapes_are_pinned` |
| D20 | `tests/integration/test_dpi_monitor.py::TestGuards::test_apply_writes_audit_rows_and_one_batched_topic_message`; `tests/integration/test_dpi_monitor.py::TestGuards::test_single_change_message_shape`; `tests/integration/test_dpi_monitor.py::TestGuards::test_without_a_forum_group_the_admin_is_never_pmd`; `tests/integration/test_dpi_monitor.py::TestGuards::test_a_failing_send_does_not_lose_the_change` |
| D21 | `tests/unit/test_cascade_auto_merge.py::TestGetAutoDemotions`; `tests/unit/test_cascade_auto_merge.py::TestMerge`; `tests/integration/test_dpi_monitor.py::TestProbeDark::test_dark_ws_moves_behind_everything_the_operator_ordered` |
| D22 | `tests/integration/test_client_dark.py::TestReverseSos::test_only_client_dark_writes_to_users`; `tests/integration/test_client_dark.py::TestReverseSos::test_a_crashing_planner_never_costs_the_cascade` |
| D23 | — |
| D24 | `tests/unit/test_admin_cascade_cmd.py::TestOverview`; `tests/unit/test_admin_cascade_cmd.py::TestReset`; `tests/unit/test_admin_cascade_cmd.py::TestToggle`; `tests/integration/test_demotion_acts.py::TestHandDemotions`; `tests/integration/test_demotion_acts.py::TestCascadeDemoteArguments`; `tests/integration/test_dpi_monitor.py::TestGuards::test_reset_clears_both_keys_logs_and_restores_the_operator_order` |
| E1 | — |
| E2 | — |
| E3 | — |
| E4 | — |
| E5 | — |
| E6 | — |
| E7 | — |
| E8 | — |
| E9 | — |
| E10 | — |
| E11 | — |
| E12 | — |
| E13 | — |
| E14 | — |
| E15 | — |
| E16 | — |
| E17 | `tests/integration/test_protocols_fingerprints.py::TestLockdownFront`; `tests/integration/test_clash_channels.py::TestLockdownProfile` |
| E18 | `tests/integration/test_alert_state.py::TestRecovery::test_other_families_get_no_recovery_post` |
| E19 | `tests/unit/test_admin_lockdown_cmd.py::TestOverview`; `tests/unit/test_admin_lockdown_cmd.py::TestTransitions`; `tests/unit/test_admin_lockdown_cmd.py::TestWithoutModule` |
| F1 | `tests/unit/test_exit_dpi_reporter.py::TestHeartbeat::test_an_empty_window_is_posted_and_advances_the_offsets` |
| F2 | `tests/unit/test_exit_dpi_reporter.py::TestReadNewLines`; `tests/unit/test_exit_dpi_reporter.py::TestParseAccess`; `tests/unit/test_exit_dpi_reporter.py::TestParsePresence`; `tests/unit/test_exit_dpi_reporter.py::TestUsageBlock`; `tests/unit/test_exit_dpi_reporter.py::TestHy2Sessions`; `tests/unit/test_exit_dpi_reporter.py::TestJournalRead` |
| F3 | `tests/unit/test_exit_dpi_reporter.py::TestUsersAddresses`; `tests/unit/test_exit_dpi_reporter.py::TestParseRejects` |
| F4 | `tests/unit/test_exit_dpi_reporter.py::TestHopTls`; `tests/unit/test_exit_dpi_reporter.py::TestHeartbeat::test_a_failed_post_keeps_the_offsets`; `tests/unit/test_exit_dpi_reporter.py::TestUsersAddressesInARun` |
| F5 | `tests/integration/test_inbound_drop.py::TestHeartbeat::test_every_report_leaves_a_row_even_an_empty_one` |
| F6 | `tests/unit/test_onlines_protocol.py::TestStorePresence`; `tests/integration/test_adviser.py::TestHy2Sessions`; `tests/integration/test_adviser.py::TestUsage` |
| F7 | `tests/integration/test_hsfail_users.py::TestIngest`; `tests/integration/test_exit_reach.py::TestTheMarkerNeverReachesTheDpiRows`; `tests/integration/test_sub_own_address.py::TestTransitHostsOnTheOtherPaths::test_exit_report_files_a_transit_host_under_the_tunnel` |
| F8 | `tests/integration/test_inbound_drop.py::TestHeartbeat` |
| F9 | — |
| F10 | `tests/integration/test_hsfail_users.py::TestBaselines` |
| F11 | `tests/integration/test_hsfail_users.py::TestTheNovember20Shape` |
| F12 | `tests/integration/test_hsfail_users.py::TestTheManager::test_users_failures_stay_on_the_dashboard_with_no_agent`; `tests/integration/test_hsfail_users.py::TestTitles::test_the_tunnel_bucket_is_never_users` |
| F13 | `tests/integration/test_hsfail_users.py::TestTitles`; `tests/integration/test_hsfail_users.py::TestTheNovember20Shape::test_the_old_reporter_still_pages_and_says_so` |
| F14 | `tests/integration/test_hsfail_users.py::TestTheJam` |
| F15 | `tests/integration/test_hsfail_users.py::TestTheNovember20Shape::test_during_the_tunnel_jam_both_say_so`; `tests/integration/test_hsfail_users.py::TestTheManager::test_probing_kicks_the_agent_but_not_during_a_jam`; `tests/integration/test_hsfail_users.py::TestTheManager::test_a_jam_found_this_tick_is_seen_this_tick` |
| F16 | — |
| F17 | `tests/integration/test_inbound_drop.py::TestDrop`; `tests/integration/test_alert_no_verdict.py::TestInboundDropWhileDemoted::test_the_journal_follows_the_stores`; `tests/unit/test_demotion_spans.py::TestUpdate`; `tests/unit/test_demotion_spans.py::TestSwitchedOffSince` |
| F18 | `tests/integration/test_inbound_drop.py::TestDrop::test_no_reports_is_not_zero_connections`; `tests/integration/test_alert_no_verdict.py::TestInboundDropBaseline`; `tests/integration/test_alert_no_verdict.py::TestInboundDropWhileDemoted`; `tests/integration/test_inbound_drop.py::TestHy2Rollup`; `tests/unit/test_demotion_spans.py::TestCovers` |
| F19 | `tests/integration/test_inbound_drop.py::TestDrop::test_an_open_alert_stays_while_reports_are_missing`; `tests/integration/test_alert_no_verdict.py::TestInboundDropAcrossARestart` |
| F20 | `tests/integration/test_inbound_drop.py::TestDrop::test_eight_quiet_hours_page`; `tests/integration/test_inbound_drop.py::TestDrop::test_six_quiet_hours_are_not_enough`; `tests/integration/test_inbound_drop.py::TestDrop::test_a_quiet_inbound_proves_nothing` |
| F21 | `tests/integration/test_inbound_drop.py::TestDrop::test_eight_quiet_hours_page`; `tests/integration/test_alert_state.py::TestOneAgentTurnPerTick::test_the_inbound_drop_alert_joins_the_same_turn` |
| F22 | `tests/integration/test_inbound_drop.py::TestDrop::test_traffic_back_clears_it`; `tests/integration/test_alert_state.py::TestRecovery::test_inbound_drop_recovers_like_protocol_down` |
| F23 | `tests/integration/test_alert_no_verdict.py::TestReporterKeys` |
| F24 | `tests/integration/test_hsfail_users.py::TestReaders::test_the_daily_summary_names_the_users_part` |
| F25 | — |
| F26 | `tests/integration/test_alert_no_verdict.py::TestInboundDropSwitchedOff::test_it_is_judged_and_never_pages` |
| F27 | `tests/integration/test_alert_no_verdict.py::TestInboundDropSwitchedOff`; `tests/unit/test_demotion_spans.py::TestSwitchedOffSince` |
| F28 | `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_a_drop_older_than_its_history_closes_with_a_note`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_a_reporting_gap_inside_it_does_not_hold_it`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_a_young_incident_with_a_reporting_gap_waits`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_a_closed_incident_is_not_closed_again` |
| F29 | `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_a_drop_older_than_its_history_closes_with_a_note`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_traffic_back_long_after_still_frees_the_key`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_after_it_the_next_drop_pages_once_four_new_days_are_in`; `tests/integration/test_alert_no_verdict.py::TestInboundDropLongIncident::test_nobody_was_told_nobody_is_told` |
| G1 | `tests/integration/test_client_telemetry.py::TestTelemetryProviders`; `tests/integration/test_client_telemetry.py::TestTelemetryProtocols`; `tests/integration/test_client_telemetry.py::TestMihomo` |
| G2 | `tests/integration/test_clash_channels.py::TestProbeEndpoint::test_204_and_a_heartbeat` |
| G3 | `tests/integration/test_clash_channels.py::TestProbeEndpoint::test_malformed_never_reaches_the_lookup`; `tests/integration/test_client_telemetry.py::TestProbeEndpoint` |
| G4 | `tests/integration/test_clash_channels.py::TestProbeEndpoint::test_unknown_is_204_without_a_row` |
| G5 | `tests/integration/test_clash_channels.py::TestProbeEndpoint::test_one_row_per_group_per_minute`; `tests/integration/test_clash_channels.py::TestProbeEndpoint::test_window_is_sixty_seconds`; `tests/integration/test_clash_channels.py::TestClientProbeSchema` |
| G6 | `tests/integration/test_client_dark.py::TestR6Collector::test_rows_through_the_reserve_alone_are_not_up`; `tests/integration/test_client_dark.py::TestR6Collector::test_demo_clients_are_not_dead_on_paid_protocols`; `tests/integration/test_client_dark.py::TestR6Collector::test_a_protocol_the_operator_switched_off_is_not_judged`; `tests/integration/test_demotion_acts.py::TestANewProtocolIsNotDead` |
| G7 | `tests/integration/test_client_dark.py::TestR6Collector::test_three_clients_up_without_hy2_and_none_with_it`; `tests/integration/test_client_dark.py::TestR6Collector::test_two_dead_clients_are_not_enough`; `tests/integration/test_client_dark.py::TestR6Collector::test_one_client_getting_through_vetoes` |
| G8 | `tests/integration/test_client_dark.py::TestR6Monitor::test_demoted_for_that_network_on_the_second_evaluation` |
| G9 | `tests/integration/test_demotion_acts.py::TestClientsAcrossNetworks` |
| G10 | `tests/integration/test_demotion_acts.py::TestClientsAcrossNetworks` |
| G11 | `tests/integration/test_client_dark.py::TestR6Collector::test_silence_is_not_a_signal` |
| G12 | `tests/integration/test_client_dark.py::TestR6Monitor::test_restored_once_a_client_gets_through_again`; `tests/integration/test_client_dark.py::TestR6Monitor::test_no_client_evidence_is_no_verdict` |
| G13 | `tests/integration/test_client_dark.py::TestReverseSos::test_only_client_dark_writes_to_users`; `tests/integration/test_client_dark.py::TestReverseSos::test_triggering_filter`; `tests/integration/test_client_dark.py::TestReverseSos::test_without_a_bot_nobody_is_messaged` |
| G14 | `tests/integration/test_client_dark.py::TestReverseSos::test_an_unreadable_limit_skips_the_event` |
| G15 | `tests/integration/test_client_dark.py::TestReverseSos::test_an_unreadable_limit_skips_the_event`; `tests/integration/test_client_dark.py::TestReverseSos::test_a_failed_claim_sends_nothing` |
| G16 | `tests/integration/test_client_dark.py::TestReverseSos::test_writes_to_the_networks_users_who_used_the_protocol`; `tests/integration/test_client_dark.py::TestReverseSos::test_the_recipient_window_is_a_day`; `tests/integration/test_client_dark.py::TestReverseSos::test_two_protocols_in_one_run_make_one_message` |
| G17 | `tests/integration/test_client_dark.py::TestReverseSos::test_once_a_day_per_user`; `tests/integration/test_client_dark.py::TestReverseSos::test_limit_survives_a_restart_and_prunes_old_entries` |
| G18 | `tests/integration/test_client_dark.py::TestReverseSos::test_once_a_day_per_user` |
| G19 | `tests/integration/test_client_dark.py::TestReverseSos::test_a_failed_send_still_counts_against_the_day` |
| G20 | `tests/integration/test_client_dark.py::TestReverseSos::test_texts`; `tests/integration/test_client_dark.py::TestReverseSos::test_ext_users_get_a_letter`; `tests/integration/test_client_dark.py::TestReverseSos::test_without_a_mailer_ext_users_are_unreachable` |
| G21 | `tests/integration/test_client_dark.py::TestReverseSos::test_one_line_in_the_ai_topic` |
| G22 | `tests/integration/test_client_health.py::TestDead`; `tests/integration/test_client_health.py::TestEndpoint`; `tests/e2e/test_dashboard_playwright.py::TestSignalsClientHealth` |
| G23 | `tests/integration/test_demotion_acts.py::TestPersonalDemotion`; `tests/integration/test_demotion_acts.py::TestPersonalCountsChecksNotRows` |
| G24 | `tests/integration/test_protocols_fingerprints.py::TestLockdownFront` |
| H1 | `tests/integration/test_neko_netstat.py::TestAccepted::test_a_stage_one_event_and_nulls` |
| H2 | `tests/integration/test_neko_netstat.py::TestRefused::test_the_scheme_in_any_case_and_spacing`; `tests/integration/test_neko_netstat.py::TestNothingNamesTheUser::test_route` |
| H3 | `tests/integration/test_neko_netstat.py::TestNothingNamesTheUser::test_no_log_line_has_the_token_or_the_address`; `tests/integration/test_neko_netstat.py::TestNothingNamesTheUser::test_the_next_request_on_the_connection_is_logged`; `tests/integration/test_neko_netstat.py::TestNothingNamesTheUser::test_installed_once` |
| H4 | `tests/integration/test_neko_netstat.py::TestRefused::test_405_for_any_other_method` |
| H5 | `tests/integration/test_neko_netstat.py::TestRefused` |
| H6 | `tests/integration/test_neko_netstat.py::TestRefused::test_401_without_an_active_token`; `tests/integration/test_neko_netstat.py::TestRefused::test_401_before_the_body_is_read`; `tests/integration/test_neko_netstat.py::TestAccepted::test_every_active_status` |
| H7 | `tests/integration/test_neko_netstat.py::TestRefused::test_429_after_30_an_hour_per_token`; `tests/integration/test_neko_netstat.py::TestRefused::test_the_limiter_forgets_idle_keys`; `tests/integration/test_neko_netstat.py::TestNothingNamesTheUser::test_the_limiter_keeps_no_token` |
| H8 | `tests/integration/test_neko_netstat.py::TestStrictBody`; `tests/integration/test_neko_netstat.py::TestRefused::test_413_over_64_kb`; `tests/integration/test_neko_netstat.py::TestRefused::test_413_by_the_length_alone`; `tests/integration/test_neko_netstat.py::TestAccepted::test_a_body_that_arrives_in_pieces_is_read_whole`; `tests/integration/test_neko_netstat.py::TestAccepted::test_events_outside_the_14_days_are_valid_but_not_kept`; `tests/integration/test_neko_netstat.py::TestAccepted::test_ts_is_floored_to_ten_minutes` |
| H9 | `tests/integration/test_neko_netstat.py::TestAccepted::test_a_valid_batch_is_stored`; `tests/integration/test_neko_netstat.py::TestAccepted::test_ids_are_random_not_a_sequence`; `tests/integration/test_neko_netstat.py::TestNothingNamesTheUser::test_the_table_has_no_token_chat_id_or_address` |
| H10 | `tests/integration/test_neko_netstat.py::TestAccepted::test_a_valid_batch_is_stored` |
| H11 | `tests/integration/test_neko_netstat.py::TestCleanup`; `tests/integration/test_neko_netstat.py::TestJob` |
| W1 | `tests/unit/test_install_bot_watchdog_sh.py::TestTheUnits`; `tests/unit/test_install_bot_watchdog_sh.py::TestInstall`; `tests/unit/test_bot_watchdog.py::TestAsTheUnitRunsIt` |
| W2 | `tests/unit/test_bot_watchdog.py::TestReadHealth`; `tests/unit/test_bot_watchdog.py::TestWhy`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_proxy_variables_are_ignored`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_a_path_slower_than_the_run_did_not_answer`; `tests/integration/test_bot_watchdog_stand.py::TestAgainstTheRealBot::test_the_bot_as_it_is_today_answers_by_both_paths`; `tests/integration/test_hop_tls.py::TestCheck` |
| W3 | `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_a_public_path_never_takes_a_cached_answer`; `tests/unit/test_bot_watchdog.py::TestReadHealth::test_a_proxys_error_page_names_who_gave_up`; `tests/integration/test_hop_tls_stand.py::TestCaddy::test_exits_caddy_over_the_pinned_hop`; `tests/unit/test_install_revssh_sh.py::TestUnits::test_exit_control_tunnel_carries_control_only` |
| W4 | `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_the_hop_by_its_name_through_a_loopback_port`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_another_certificate_gets_nothing`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_the_pin_is_the_only_trust_anchor`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_a_closed_port_on_a_tunnel_path_is_the_tunnel`; `tests/integration/test_bot_watchdog_stand.py::TestAgainstTheRealBot::test_another_certificate_on_the_tunnel_path_is_not_an_answer`; `tests/unit/test_install_revssh_sh.py::TestUnits::test_de_tunnel_listens_on_its_four_docker_bridge_ports`; `tests/unit/test_install_revssh_sh.py::TestInstall::test_de_does_not_take_a_port_something_else_holds`; `tests/integration/test_hop_tls.py::TestListener::test_the_same_app_over_tls` |
| W5 | `tests/unit/test_bot_watchdog.py::TestVerdict` |
| W6 | `tests/unit/test_bot_watchdog.py::TestVerdict::test_every_path_answers`; `tests/unit/test_bot_watchdog.py::TestRuns::test_all_is_well_and_nothing_is_said` |
| W7 | `tests/unit/test_bot_watchdog.py::TestVerdict::test_alive_with_one_path_down_names_the_path`; `tests/unit/test_bot_watchdog.py::TestRuns::test_alive_with_one_path_down_reads_differently`; `tests/integration/test_bot_watchdog_stand.py::TestAgainstTheRealBot::test_one_listener_gone_then_the_whole_bot_then_back` |
| W8 | `tests/unit/test_bot_watchdog.py::TestVerdict::test_nothing_answers`; `tests/unit/test_bot_watchdog.py::TestRuns::test_nothing_answers_is_said_once_then_the_recovery`; `tests/integration/test_bot_watchdog_stand.py::TestAgainstTheRealBot::test_one_listener_gone_then_the_whole_bot_then_back` |
| W9 | `tests/unit/test_bot_watchdog.py::TestStreak`; `tests/unit/test_bot_watchdog.py::TestRuns::test_a_reboot_neither_loses_the_incident_nor_raises_it_again`; `tests/unit/test_bot_watchdog.py::TestRuns::test_a_reboot_in_the_middle_of_a_count_starts_it_again`; `tests/unit/test_bot_watchdog.py::TestRuns::test_the_state_is_private_and_written_whole`; `tests/unit/test_bot_watchdog.py::TestRuns::test_a_damaged_state_file_starts_fresh`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_what_a_run_saw_is_stored_before_it_speaks` |
| W10 | `tests/unit/test_bot_watchdog.py::TestStreak::test_a_failure_is_due_on_its_second_run_in_a_row`; `tests/unit/test_bot_watchdog.py::TestStreak::test_a_recovery_takes_three`; `tests/unit/test_bot_watchdog.py::TestStreak::test_two_failures_hours_apart_are_not_two_in_a_row`; `tests/unit/test_bot_watchdog.py::TestRuns::test_nothing_answers_is_said_once_then_the_recovery` |
| W11 | `tests/unit/test_bot_watchdog.py::TestStreak::test_what_was_already_said_is_never_due`; `tests/unit/test_bot_watchdog.py::TestRuns::test_all_is_well_and_nothing_is_said` |
| W12 | `tests/unit/test_bot_watchdog.py::TestRuns::test_every_change_of_the_verdict_is_one_message`; `tests/unit/test_bot_watchdog.py::TestRuns::test_it_goes_to_the_topic_with_the_watchdog_bots_token`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_send_posts_json_to_the_bot_api`; `tests/unit/test_bot_watchdog.py::TestTheTokenStaysOutOfSight` |
| W13 | `tests/unit/test_bot_watchdog.py::TestTheTokenStaysOutOfSight::test_200_without_ok_true_is_not_taken`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_a_telegram_that_hangs_is_not_delivered_and_does_not_hold_the_run` |
| W14 | `tests/unit/test_bot_watchdog.py::TestRuns::test_a_reboot_neither_loses_the_incident_nor_raises_it_again`; `tests/unit/test_bot_watchdog.py::TestRuns::test_every_change_of_the_verdict_is_one_message` |
| W15 | `tests/unit/test_bot_watchdog.py::TestRuns::test_a_message_telegram_did_not_take_is_said_on_the_next_run`; `tests/unit/test_bot_watchdog.py::TestRuns::test_this_hosts_own_network_loss_raises_nothing`; `tests/unit/test_bot_watchdog.py::TestRuns::test_only_what_this_run_saw_is_ever_said` |
| W16 | `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_roots_manual_file_wins_and_the_bot_is_not_asked`; `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_a_manual_file_without_a_token_does_not_win` |
| W17 | `tests/unit/test_bot_watchdog.py::TestNoSettingsYet` |
| W18 | `tests/integration/test_watchdog_link.py::TestTelegramAge`; `tests/integration/test_bot_watchdog_stand.py::TestTheSettingsContract::test_the_bots_word_on_telegram_reads_as_mute`; `tests/unit/test_bot_watchdog.py::TestReadHealth::test_the_telegram_field`; `tests/unit/test_bot_watchdog.py::TestReadHealth::test_an_age_that_is_not_one_is_no_age`; `tests/unit/test_bot_watchdog.py::TestVerdict::test_a_bot_without_the_field_is_never_mute`; `tests/integration/test_bot_watchdog_stand.py::TestAgainstTheRealBot::test_the_bot_as_it_is_today_answers_by_both_paths` |
| W19 | `tests/unit/test_bot_watchdog.py::TestVerdict::test_the_bot_alive_but_mute`; `tests/unit/test_bot_watchdog.py::TestRuns::test_the_bot_alive_but_mute`; `tests/unit/test_bot_watchdog.py::TestRuns::test_mute_with_a_path_down_and_the_way_out_of_it` |
| X1 | `tests/integration/test_watchdog_link.py::TestTheDashboardsRoutes`; `tests/e2e/test_dashboard_playwright.py::TestWatchdogSettings` |
| X2 | `tests/unit/test_token_envelope.py`; `tests/unit/test_install_bot_watchdog_sh.py::TestTheKey`; `tests/integration/test_watchdog_link.py::TestHandout::test_the_fingerprint_is_the_watchdogs_own`; `tests/e2e/test_dashboard_playwright.py::TestWatchdogSettings::test_the_browser_seals_and_the_watchdog_fetches`; `tests/e2e/test_dashboard_playwright.py::TestWatchdogSettings::test_the_main_bots_token_never_leaves_the_page`; `tests/e2e/test_dashboard_playwright.py::TestWatchdogSettings::test_without_a_fingerprint_nothing_is_sent` |
| X3 | `tests/integration/test_watchdog_link.py::TestApply`; `tests/integration/test_watchdog_link.py::TestPostTest`; `tests/integration/test_bot_token_change.py` |
| X4 | `tests/integration/test_watchdog_link.py::TestApply::test_a_refusal_keeps_what_was_there`; `tests/integration/test_watchdog_link.py::TestApply::test_a_bot_that_cannot_write_there_is_found_now`; `tests/e2e/test_dashboard_playwright.py::TestWatchdogSettings::test_a_bot_that_cannot_write_to_the_topic_is_shown_why` |
| X5 | `tests/integration/test_watchdog_link.py::TestApply::test_a_good_token_is_checked_tried_and_held`; `tests/integration/test_watchdog_link.py::TestApply::test_the_token_reaches_no_disk_no_log_and_no_answer`; `tests/integration/test_watchdog_link.py::TestHandout::test_a_token_nobody_came_for_is_forgotten` |
| X6 | `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_it_asks_over_the_pinned_path_with_the_key_in_a_header`; `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_not_asked_while_that_path_does_not_answer`; `tests/unit/test_bot_watchdog.py::TestConfig::test_the_settings_never_ride_a_public_chain`; `tests/integration/test_bot_watchdog_stand.py::TestTheSettingsContract::test_the_token_goes_from_the_bots_service_to_the_watchdogs_file`; `tests/integration/test_bot_watchdog_stand.py::TestAgainstTheRealBot::test_a_bot_nobody_gave_a_fingerprint_answers_404_and_that_is_quiet` |
| X7 | `tests/integration/test_watchdog_link.py::TestTheWatchdogsRoute`; `tests/integration/test_watchdog_link.py::TestHandout::test_never_through_a_proxy_whatever_the_key`; `tests/integration/test_watchdog_link.py::TestHandout::test_any_other_key_is_refused`; `tests/integration/test_bot_watchdog_stand.py::TestTheSettingsContract::test_another_key_gets_nothing_and_is_told_what_to_do` |
| X8 | `tests/integration/test_watchdog_link.py::TestTheWatchdogsRoute::test_as_if_there_were_no_route_until_a_fingerprint_is_given`; `tests/integration/test_watchdog_link.py::TestTheWatchdogsRoute::test_no_key_another_key_another_scheme` |
| X9 | `tests/integration/test_watchdog_link.py::TestHandout::test_the_bot_sees_when_the_watchdog_last_came`; `tests/e2e/test_dashboard_playwright.py::TestWatchdogSettings::test_the_browser_seals_and_the_watchdog_fetches` |
| X10 | `tests/integration/test_watchdog_link.py::TestHandout::test_a_version_never_travels_without_its_token`; `tests/integration/test_watchdog_link.py::TestHandout::test_a_watchdog_ahead_of_the_record_gets_the_next_number`; `tests/integration/test_bot_watchdog_stand.py::TestTheSettingsContract::test_a_token_nobody_fetched_in_time_is_not_handed_out_later` |
| X11 | `tests/integration/test_watchdog_link.py::TestHandout::test_named_back_it_is_forgotten_here` |
| X12 | `tests/integration/test_watchdog_link.py::TestHandout::test_the_new_version_comes_with_its_token`; `tests/integration/test_watchdog_link.py::TestTheWatchdogsRoute::test_the_key_in_the_header_gets_the_settings` |
| X13 | `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_new_settings_are_written_here_and_named_back`; `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_an_answer_that_is_not_settings_is_not_kept`; `tests/unit/test_bot_watchdog.py::TestNoSettingsYet::test_the_hello_is_said_once_per_version`; `tests/integration/test_bot_watchdog_stand.py::TestTheSettingsContract::test_the_token_goes_from_the_bots_service_to_the_watchdogs_file`; `tests/integration/test_bot_watchdog_stand.py::TestTheSettingsContract::test_a_new_topic_arrives_as_the_next_version` |
| X14 | `tests/unit/test_bot_watchdog.py::TestSettingsFromTheBot::test_new_settings_are_written_here_and_named_back`; `tests/unit/test_bot_watchdog.py::TestOnTheWire::test_settings_asked_for_real`; `tests/integration/test_watchdog_link.py::TestHandout::test_named_back_it_is_forgotten_here`; `tests/integration/test_watchdog_link.py::TestHandout::test_a_restart_between_the_handout_and_the_answer`; `tests/integration/test_watchdog_link.py::TestHandout::test_a_watchdog_that_lost_what_it_took_is_seen` |
| U1 | `tests/unit/test_xray_user_sync.py::TestTheRun::test_one_run_at_a_time`; `tests/unit/test_xray_user_sync.py::TestTheRun::test_a_run_by_hand_before_the_timers_first`; `tests/unit/test_install_user_sync_sh.py` |
| U2 | `tests/unit/test_xray_user_sync.py::TestWhoIsWanted`; `tests/unit/test_xray_user_sync.py::TestTheXrayCalls::test_who_is_in`; `tests/unit/test_xray_user_sync.py::TestTheXrayCalls::test_the_database_is_where_the_container_has_it`; `tests/integration/test_user_sync_stand.py` |
| U3 | `tests/unit/test_xray_user_sync.py::TestTheXrayCalls::test_an_answer_that_does_not_read_is_not_an_empty_inbound`; `tests/unit/test_xray_user_sync.py::TestTheXrayCalls::test_no_database_to_be_found` |
| U4 | `tests/unit/test_xray_user_sync.py::TestWhatCannotBeDone::test_xray_that_does_not_answer`; `tests/unit/test_xray_user_sync.py::TestWhatCannotBeDone::test_a_database_that_does_not_read` |
| U5, U6 | `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_a_quiet_minute_touches_nothing`; `tests/unit/test_xray_user_sync.py::TestTheRun::test_status_says_who_and_why` |
| U7, U8 | `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_out_for_a_moment_is_not_lost`; `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_a_key_that_ran_out_is_not_brought_back`; `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_lost_after_the_first_look_waits_for_its_own_second_look` |
| U9 | `tests/integration/test_user_sync_stand.py`; `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_everybody_lost_comes_back_in_one_call`; `tests/unit/test_xray_user_sync.py::TestTheXrayCalls::test_adding`; `tests/unit/test_xray_user_sync.py::TestWhatCannotBeDone::test_which_key_xray_takes`; `tests/unit/test_xray_user_sync.py::TestWhatCannotBeDone::test_a_key_that_does_not_fit_holds_nobody_else_up`; `tests/integration/test_user_sync_stand.py::test_a_key_that_does_not_fit_keeps_nobody_else_out` |
| U10 | `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_turned_off_while_it_was_being_added`; `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_given_a_new_key_while_it_was_being_added`; `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_the_panel_was_quicker_to_take_it_out`; `tests/unit/test_xray_user_sync.py::TestTheLostComeBack::test_it_removes_nobody_it_did_not_add` |
| U11, U12 | `tests/unit/test_xray_user_sync.py::TestWhatCannotBeDone::test_how_long_somebody_is_lost` |
| U13 | `tests/unit/test_xray_user_sync.py::TestTheRun::test_no_name_and_no_key_in_the_log_or_the_state`; `tests/unit/test_xray_user_sync.py::TestTheRun::test_status_looks_and_changes_nothing`; `tests/unit/test_healthcheck_exit_users.py::TestTheSyncsState::test_what_the_real_script_writes` |
| U14 | `tests/unit/test_healthcheck_exit_users.py::TestWhoIsLost`; `tests/unit/test_healthcheck_exit_users.py::TestTheExitScript` |
| U15–U18 | `tests/unit/test_healthcheck_exit_users.py::TestTheVerdict` |
| U19–U21 | `tests/unit/test_healthcheck_exit_users.py::TestTheSyncsState`; `tests/unit/test_healthcheck_exit_users.py::TestTheVerdict::test_what_the_bot_reads`; `tests/unit/test_healthcheck_exit_users.py::TestTheVerdict::test_a_sync_that_stopped_is_a_warning_of_its_own`; `tests/unit/test_install_user_sync_sh.py::test_taken_off_is_not_broken` |
| U22 | `tests/integration/test_adviser.py::TestHealthcheckAlerts`; `tests/unit/test_healthcheck_exit_users.py::TestTheVerdict::test_what_the_admin_reads_fits_the_alert` |
| S1 | `tests/unit/test_install_de_backup_sh.py::TestTheUnits::test_the_job`; `tests/unit/test_install_de_backup_sh.py::TestOnExit`; `tests/unit/test_de_backup_push.py::test_as_the_timer_runs_it`; `tests/unit/test_de_backup_push.py::TestTheState::test_one_run_at_a_time` |
| S2 | `tests/unit/test_de_backup_push.py::TestTheList`; `tests/integration/test_de_backup_stand.py::test_an_edit_in_the_panel_gets_to_de_without_a_restart` |
| S3, S4 | `tests/unit/test_de_backup_push.py::TestWhatFails`; `tests/unit/test_de_backup_push.py::TestAKeyThatDoesNotFit::test_nobody_is_left` |
| S5, S6 | `tests/unit/test_de_backup_push.py::TestAKeyThatDoesNotFit`; `tests/integration/test_de_backup_stand.py::test_one_key_that_does_not_fit_holds_nobody_up` |
| S7 | `tests/unit/test_de_backup_push.py::TestTheList::test_one_order_whatever_the_panels`; `tests/unit/test_de_backup_push.py::TestTheState::test_no_name_and_no_key_in_the_log_or_the_state` |
| S8 | `tests/unit/test_install_de_backup_sh.py::TestOnExit::test_what_ssh_makes_of_the_config`; `tests/unit/test_install_de_backup_sh.py::TestOnExit::test_de_moved`; `tests/unit/test_install_de_backup_sh.py::TestOnExit::test_nothing_is_trusted_on_first_use`; `tests/integration/test_de_backup_stand.py::test_the_push_key_opens_one_door` |
| S9 | `tests/integration/test_de_backup_stand.py::test_the_push_key_opens_one_door`; `tests/unit/test_install_de_backup_sh.py::TestOnDe::test_who_may_bring_the_list_is_only_read` |
| S10 | `tests/unit/test_de_backup_apply.py::TestARefusal`; `tests/unit/test_de_backup_apply.py::test_what_exit_sends_de_takes` |
| S11 | `tests/unit/test_de_backup_apply.py::TestTheList::test_what_exit_does_not_decide`; `tests/unit/test_de_backup_apply.py::TestItsOwnAddresses`; `tests/integration/test_de_backup_stand.py::test_people_on_the_spare_do_not_get_to_des_own_services` |
| S12, S13 | `tests/unit/test_de_backup_apply.py::TestTheList::test_the_same_list_restarts_nothing`; `tests/unit/test_de_backup_apply.py::TestItsOwnAddresses::test_other_peoples_containers_restart_nothing`; `tests/integration/test_de_backup_stand.py::test_an_edit_in_the_panel_gets_to_de_without_a_restart` |
| S14 | `tests/unit/test_de_backup_apply.py::TestARefusal::test_xray_does_not_take_the_config` |
| S15 | `tests/unit/test_de_backup_apply.py::TestTheList::test_an_edit_is_taken`; `tests/integration/test_de_backup_stand.py::test_an_edit_in_the_panel_gets_to_de_without_a_restart` |
| S16 | `tests/unit/test_de_backup_apply.py::TestTheSpareItself` |
| S17, S18 | `tests/unit/test_de_backup_push.py::TestTheState`; `tests/unit/test_de_backup_push.py::TestWhatFails::test_the_next_one_that_works_clears_it` |
| S19 | `tests/unit/test_healthcheck_exit_spare.py::TestTheFacts`; `tests/unit/test_healthcheck_exit_spare.py::TestTheExitScript` |
| S20–S22 | `tests/unit/test_healthcheck_exit_spare.py::TestTheVerdict`; `tests/unit/test_healthcheck_exit_spare.py::TestTheReport` |
| S23 | `tests/integration/test_adviser.py::TestHealthcheckAlerts::test_a_finding_may_ask_to_be_said_once` |

## Пробелы в тестах

- A1 — джоба `health_check` и её обёртка `_health_check_sync` не тестируются: тесты зовут `HealthChecker` напрямую.
- B2 — проверки CPU, RAM, диска, Telegram API, агента, sidecar перезагрузки xray и inbound'ов локальной панели (`check_cpu` … `check_xui_inbounds`) без тестов; `run_once` проверяют на поддельных проверках.
- B14 — кнопка «✅ Понятно» в Telegram (`AlertAckHandler.handle`: только админ, правка сообщения) без теста; покрыты `AlertManager.ack` и ACK из дашборда.
- D23, E1–E16 — детектор lockdown целиком: `DPIMonitor._run_lockdown`, `evaluate_lockdown` (сигнатура, серии 2 и 12, заморозки, режимы on и off, снимает только своё), запись `lockdown_mode`, аудит `lockdown_auto_on` / `lockdown_auto_off`, `format_lockdown_html`. §30 описывает такие тесты, в репозитории их нет.
- E18 — `check_lockdown_active` (тревога `lockdown:active`) без своего теста; есть только тест, что у этого ключа нет «Восстановилось».
- F9 — `_dpi_collect_sync` и `_dpi_hy2_rows` (строки `hy2-8400` из `hy2_auth_log`, строка `*GLOBAL*` с обрывами TCP) без теста; тесты инбаундов кладут строки `hy2-8400` сами.
- F16 — `check_dpi_short_sessions` и `check_dpi_rst_spike` без тестов, есть только поддельные тревоги с их ключами. Что dpi_short никогда не срабатывает, тоже никто не проверяет.
- C20 — что при пустом ответе открытые `reach:*` лечатся: тест проверяет только сам ответ (`'reach:'`, пустой список).
- C26 — `collect_all` (свежая сессия рядом со слоями, её ответ кладётся в слой B) и сам скрипт `FRESH_SH` в контейнере без теста: тесты подменяют `docker exec` готовыми ответами. Скрипт проверен на проде 04.12 вручную (ответ 204 за 1 с, новый «client connected» на exit).
- F25 — разбор агента в ежедневной сводке (запись в `dpi_reports.kimi_analysis`) без теста; тест сводки идёт с выключенным агентом.
- W1 — юнит под настоящим systemd тесты не запускают: они читают его файл и запускают скрипт так же (`python3 -I`). `DynamicUser`, `LoadCredential` и `StateDirectory` проверила установка на DE 24.12 (systemd 252): первый запуск руками закончился `Result=success`, с тех пор юнит идёт по таймеру.
- W3 — коды 52x и 502 разбираются только на поддельных ответах. Сам путь через настоящие Cloudflare и Caddy сторож проходит на проде с 24.12: ответ 200.
- W4 — проброс туннеля DE и строки sshd на entry тесты проверяют только как текст юнита и ранбука. На проде проброс работает с 24.12; настоящий ssh с `PermitOpen`, отказ при пропущенном шаге 1 и откат туннеля прогнаны на стенде с настоящим sshd, которого в репозитории нет (§83).
- X3 — настоящий Telegram не спрашивался: `check_token` и `post_test` в тестах службы подменены, у `post_test` проверен разбор ответов на поддельной сессии `requests`.
- X7 — что запрос сторожа по туннелю DE приходит без заголовков прокси, а через Caddy и Cloudflare — с ними, проверено как правило на заголовках; настоящие Caddy, Cloudflare и ssh не поднимались.
- X9 — тревоги «сторож молчит» нет: строку в блоке надо увидеть глазами.
- U1 — тесты читают файлы юнита и таймера и запускают скрипт так же (`python3 -I`). Под настоящим systemd установка, прогон по таймеру и снятие посреди прогона проверены один раз руками, в контейнере (2026-12-24). На exit сверка ещё не стоит.
- U2, U9 — что делают настоящие панель и xray, проверяет только стенд `tests/integration/test_user_sync_stand.py` (docker): CI его пропускает, запускать руками.
- S2, S9, S11, S15 — настоящие панель, sshd и xray есть только в стенде `tests/integration/test_de_backup_stand.py` (docker): CI его пропускает, запускать руками.
- S1, S15 — под настоящим systemd установка на оба узла по `docs/runbooks/de_backup.md` поверх прежних скриптов, прогон по таймеру, подъём упавшего входа и снятие посреди прогона проверены один раз руками, в контейнерах (2026-12-26). На серверах пока прежние скрипты.
- S16, S20 — никто не проверяет сам, что запасной вход и правда пускает людей: порт отвечает и при ушедших часах DE, и при лежащем туннеле DE → entry. 18–19 декабря 2026 вход так и молчал, со списком и открытым портом. Пока это смотрят руками, по `docs/runbooks/de_backup.md`, шаг 3.
