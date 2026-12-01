# Этап 2 «Неизменяемых правил NekoVPN»: данные (01.12.2026)

Изучение по ТЗ «Неизменяемые правила NekoVPN» (Claude Doc владельца, 25.11–01.12.2026): требования Т2 и Т5, вопросы 9, 12 и 16. Здесь только данные.
- Подписанные настройки (`bot/neko/settings.source.json`) не тронуты.
- Профиль бота (`bot/services/subscription.py`) не тронут.
- Что из этого брать — решает владелец.

| Файл | Что в нём |
|---|---|
| `preinstall_ru_apps.json` | перечни обязательной предустановки 2021–2027 по распоряжениям; пакеты Android со сверкой по Google Play и RuStore; сравнение с `bypass_apps` |
| `bypass_apps.preinstall_additions.candidate.json` | 10 пакетов из перечней для смартфонов, которых нет в `bypass_apps` |
| `pc_process_names.candidate.json` | имена процессов Windows и macOS для `PROCESS-NAME → DIRECT` в профиле FlClash |
| `ip_check_services.candidate.json` | сервисы «какой у меня IP» для DIRECT в начале правил, конфликты, адреса, которые для DIRECT не годятся |

## 1. Предустановка 2021–2027

Перечни сверены по текстам распоряжений: PDF с pravo.gov.ru и government.ru, полные тексты на «Гаранте». Каждый перечень заменяет предыдущий.

| Год | Распоряжение | Что поменялось на смартфонах |
|---|---|---|
| 2021 | 31.12.2020 № 3704-р, с 01.04.2021 | первый перечень, 16 программ: Яндекс (Браузер, поиск, Карты, Диск), Почта Mail.ru, ICQ, Маруся, Новости Mail.ru, OK Live, ВКонтакте, Одноклассники, Mir Pay, Госуслуги, МойОфис Документы, Kaspersky Internet Security, Applist.ru |
| 2022 | 31.07.2021 № 2129-р | те же 16; на ПК поправками добавлен Яндекс Браузер |
| 2023 | 13.08.2022 № 2234-р | + 2ГИС, Литрес; Kaspersky Internet Security → Kaspersky Free; поправками AppList → RuStore, ICQ → VK Мессенджер, + Честный знак |
| 2024 | 01.08.2023 № 2063-р | Новости Mail.ru → Дзен, OK Live → Rutube |
| 2025 | 25.07.2024 № 1972-р | с 01.09.2025 (№ 2240-р) VK Мессенджер → MAX |
| 2026 | 19.08.2025 № 2241-р | Rutube → VK Видео (Единое Видео) |
| 2027 | 27.07.2026 № 1977-р | Маруся → Алиса AI; в разделе смартфонов 19 позиций, Известия насчитали 18 |

**Не хватает в `bypass_apps` — 10 пакетов** из перечней для смартфонов (`bypass_apps.preinstall_additions.candidate.json`):

| Пакет | Приложение | Годы | Сверка |
|---|---|---|---|
| `com.kms.free` | Kaspersky: Антивирус и Защита | 2021–2027 | RuStore |
| `com.kaspersky.security.cloud` | Kaspersky Security Cloud | одно из имён в перечнях | ни в одном магазине, APK4Fun |
| `com.ncloudtech.cloudoffice` | МойОфис Документы | 2021–2027 | GP + RuStore |
| `ru.litres.android` | Литрес: Книги и аудиокниги | 2023–2027 | GP + RuStore |
| `com.yandex.browser.corp` | Яндекс Браузер для организаций | имя из перечня 2027 | GP + RuStore |
| `ru.mail.search.electroscope` | Маруся | 2021–2026 | GP + RuStore |
| `ru.mail.mailnews` | Новости Mail.ru | 2021–2023 | RuStore |
| `ru.ok.live` | OK Live | 2021–2023 | снят из магазинов, старая ссылка Google Play |
| `com.icq.mobile.client` | ICQ | 2021–2023 | RuStore (страница осталась) |
| `com.minsvyaz.applist` | App List Минцифры | 2021–2022 | снят, ссылка Google Play на TAdviser |

- Маруся, Новости Mail.ru, OK Live и Браузер для организаций попадают под префиксы семейств (`ru.mail.`, `ru.ok.`, `com.yandex.`). Касперский, МойОфис, Литрес, ICQ и App List — нет, их нужно перечислить явно.
- ICQ, OK Live, App List и Security Cloud закрыты или сняты. Их пакеты остались на телефонах 2021–2023 годов, поэтому они в списке.
- Остальные 21 пакет перечней уже есть в `bypass_apps`. `ru.vk.store` 20.11 был взят на слово владельца, теперь его подтверждает страница RuStore.
- Google Play с регионом RU (`gl=RU`) отвечает 404 на все проверенные приложения VK и Mail.ru, в том числе MAX: в России их ставят из RuStore.

**Решить владельцу:**
- **Раздел телевизоров.** У 9 приложений из него есть версия для телефона, и её нет в `bypass_apps`: Первый (`com.ipspirates.ort`), НТВ (`ru.ntv.client`), START (`ru.start.androidmobile`), Amediateka (`com.amdteka`), «попкорн.билайн», бывший Билайн ТВ (`com.spbtv.rosing`), Триколор (`com.gsgroup.tricoloronline.mobile`), Movix (`com.ertelecom.domrutv`), Лайм HD TV (`com.infolink.limeiptv`), 24ТВ (`ru.ag.a24htv`). В файл добавлений они не вошли.
- **Другие приложения тех же правообладателей**, которых нет в перечнях: Касперский (менеджер паролей, Who Calls, SafeKids, PetKa, свой VPN), МойОфис (МоиДокументы, Mailion, МойСквадус), Литрес «Читай», Честный знак для бизнеса и проверяющих. Список — в `related_not_listed`.
- **Компьютеры** в перечнях: Яндекс Браузер, МойОфис Стандартный и Kaspersky Free. Пакетов у них нет, имена процессов — в разделе 2.

## 2. Имена процессов на ПК: `pc_process_names.candidate.json`

**Как mihomo сравнивает имена** (проверено по исходникам mihomo и форка FlClash):
- `PROCESS-NAME` сравнивает без учёта регистра.
- На Windows сравнивается имя exe вместе с `.exe`.
- На macOS — имя исполняемого файла из полного пути, а не 16 символов из `top`. У Chromium и Electron сетевой сервис живёт в отдельном `<Имя> Helper`, поэтому его нужно указывать рядом с главным именем.
- На Android то же правило сравнивает имя пакета. Значит, `bypass_apps` подходит для `PROCESS-NAME` как есть.

**Закрепить (`rules_pin`), с источником у каждого имени:**
- **Windows, 20 имён:**
  - Яндекс: `browser.exe`, `service_update.exe`, `yupdate-exec.exe`, `Яндекс Музыка.exe` и `Yandex Music.exe`, `YandexDisk2.exe`, `YandexDisk4.exe`, `YandexTelemost.exe`.
  - MAX: `MAX.exe` и `MAX-service.exe`. Сервис отдельно ходит в сеть, через него идут звонки и обновления.
  - VK: `VK Мессенджер.exe`, `vkcalls.exe`, `DiskO.exe`.
  - Прочие: `MyOffice Text.exe`, 2ГИС (`grym.exe` и две его службы), `TrueConf.exe`, `ktalk.exe`/`Толк.exe`.
- **macOS, 8 имён:** `Yandex` + `Yandex Helper`, `Яндекс Музыка` + `Яндекс Музыка Helper`, `Yandex.Disk.2`, `TrueConf Client`, `Толк` + `Толк Helper (Renderer)`.
- **Что это даёт.** TCP этих приложений почти весь и так идёт напрямую через `category-ru`. Правило процесса в начале добавит их UDP (звонки MAX и VK сейчас уходят в группу звонков) и иностранные адреса (`api.ipify.org` у MAX).

**Проверить на машине (`check_on_a_machine`, 29 имён).** Они выведены из правил именования, а не найдены в источниках: MAX, VK Мессенджер и VK Звонки на macOS, хелперы Electron, редакторы МойОфис 26.x, слишком общие `Cloud.exe` и `2GIS.exe`. Для macOS-приложений без найденного имени предложены правила по пути (`name_not_found`).

**Касперский на ПК закреплять нельзя.** `avp.exe` (Windows) и сетевое расширение `com.kaspersky.kav.sysext` (macOS) заново открывают соединения браузера, которые проверяет антивирус. Правило DIRECT для них выпустит мимо VPN весь проверяемый трафик, заблокированные сайты тоже. Свои обновления и KSN Касперский и так шлёт напрямую: его домены входят в `category-ru`.

**Совпадения с чужими программами.**
- `browser.exe` и `service_update.exe` — общие имена. Точнее правило по пути: `\Yandex\YandexBrowser\Application\browser.exe`.
- На macOS имя `MAX` совпадёт и с музыкальной программой Max (Cycling '74).

**Нет версии для ПК** (`no_desktop_app`): VK Музыка, VK Видео, Почта Mail.ru, Алиса (живёт в Яндекс Браузере), ЛитРес, Кинопоиск, Okko, PREMIER, START, RuStore, Госуслуги, Госключ. Яндекс Мессенджер переехал в Телемост. ПК-версию 2ГИС перестали поддерживать в ноябре 2026.

## 3. «Какой у меня IP»: `ip_check_services.candidate.json`

**Что спрашивает MAX.** У MAX шесть зашитых источников адреса (Хабр 1006666, PDF RKS Global). Приложение опрашивает их разом и берёт первый ответ.
- Российские `ipv4-internet.yandex.net`, `ipv6-internet.yandex.net` и `ip.mail.ru` уже идут напрямую: их покрывает `GEOSITE,category-ru`, а QUIC:443 — правило RU QUIC.
- Иностранные `api.ipify.org`, `checkip.amazonaws.com` и `ifconfig.me` сейчас уходят в `MATCH,VPN`. Поэтому часть отчётов MAX несёт адрес выхода.

**Кандидат в DIRECT — 79 имён:** ipify, checkip AWS, ifconfig.me/.co/.io, icanhazip, wtfismyip, ipapi.co, db-ip, ipdata, ipregistry, IP2Location, MaxMind и другие. У каждого имени есть источник.
- Ставить список выше `NETWORK,UDP`, иначе HTTP/3 к этим адресам уйдёт в группу звонков.
- Списки бота (`rule_lists`) пишут запись как `+.<имя>`, с поддоменами. Для этих 79 имён так безопасно: ни одно не родитель адреса, который спрашивает NekoVPN. Поэтому `ip.sb`, `ipinfo.io` и `ident.me` в список не вошли.

**Конфликты:**
- **Главный экран NekoVPN.** Флаг страны в простом виде и карточка IP спрашивают `api.ip.sb`, `ipinfo.io`, `ipwho.is`, `get.geojs.io`, `api.country.is`, `api.ipquery.io` и `ident.me` по правилам профиля. С DIRECT приложение покажет настоящий адрес и «RU», будто VPN не работает. Эти 7 имён в список не включены.
  - Правило `PROCESS-NAME` для NekoVPN тут не поможет: пробу набирает само ядро, а не приложение.
  - Чинить в клиенте: проба через выбранную группу прокси.
  - Запросы «качества IP» (ip-api.com, iplocate.io, api.ipapi.is, proxycheck.io) передают адрес в запросе. От маршрута они не зависят, поэтому эти имена в списке остались.
- **Полевой тест.** Шаги 1 и 7 `docs/runbooks/flclash_field_test.md` открывают `ifconfig.me`. После DIRECT проверку нужно перевести на `2ip.io`: его в списке нет.

**Не для DIRECT** (раздел `not_direct`):
- **Проверочные адреса MAX** (`main.telegram.org`, `mmg.whatsapp.net`, `gstatic.com`, `mtalk.google.com`, `gosuslugi.ru`, `api.oneme.ru`, `calls.okcdn.ru`): MAX стучится к ним ping и TCP:443. Telegram и WhatsApp заблокированы и остаются в туннеле. Список пригодится детектору (Т6).
- **DNS-эхо** (`myip.opendns.com`, `o-o.myaddr.l.google.com`, `whoami.akamai.net`, `whoami.cloudflare`): запрос идёт прямо на IP сервера имён, правило по домену его не поймает. Ловит только перехват DNS в TUN, а это настройка клиента.
- **STUN** (Google, Cloudflare, Twilio): UDP на IP:порт. Только для справки, звонки трогать нельзя. Имён STUN у VK и Яндекса не нашлось.
- **Страницы проверки утечек** (2ip.io, whoer.net, ipleak.net, browserleaks.com), `httpbin.org`, Speedtest и `/cdn-cgi/trace` Cloudflare: это сайты, а не API, или путь, который не выразить правилом по имени.

**Готовый список.** У v2fly есть `category-ip-geo-detect`: 1668 строк, есть сборки для mihomo и sing-box. Целиком он не годится: в нём все 7 имён NekoVPN и целые сайты.

## Что решить владельцу

1. Добавить 10 пакетов из `bypass_apps.preinstall_additions.candidate.json` в `bypass_apps`. Это прямо следует из решения 25.11 (вопрос 16).
2. Раздел телевизоров: 9 телефонных версий (раздел 1) — добавлять или нет.
3. Другие приложения Касперского, МойОфис, Литрес и Честного знака (`related_not_listed`) — добавлять или нет.
4. Семь адресов карточки IP NekoVPN оставить вне DIRECT или переделать пробу в клиенте.
5. Полевой тест: перевести проверку адреса выхода с `ifconfig.me` на `2ip.io`.

## Как собрано

- **Перечни.** Распоряжения прочитаны целиком. Тексты 2021, 2023 и 2027 годов — PDF с government.ru и publication.pravo.gov.ru. Тексты 2022, 2024–2026 годов и поправки — «Гарант», поправка 2025 года — обзор «КонсультантПлюс».
- **Пакеты.** Пакеты найдены поиском RuStore и в вебе и сверены 01.12.2026 по страницам Google Play и RuStore: 62 пакета. Для каждого записаны код ответа, название и разработчик. Пакеты, которых нет ни в одном магазине, подтверждены старыми ссылками Google Play (`package_sources`).
- **Сервисы IP и имена процессов.**
  - Источники: Хабр 1006394 и 1006666, PDF-отчёт RKS Global (обновление 16.04.2026), отчёт InterSecLab о MAX и список v2fly `category-ip-geo-detect`.
  - Документация сервисов и производителей, исходники mihomo и форка FlClash.
  - У каждой записи свой источник. Уровень доказательства процессов: `vendor`, `third_party`, `rule_set`, `inferred`.
