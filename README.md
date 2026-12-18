# NimbusDesk

[Задание](ASSIGNMENT.md) | [Отчёт](reports/REPORT.md) | [Правила оценки](reports/RUBRIC.md)

## Запуск

Нужны Windows x64, Python 3.12, 16 ГиБ ОЗУ и 12 ГиБ на диске. Выполните команды в PowerShell из корня проекта с доступом к интернету.

```powershell
python -m pip install uv==0.13.9
python run.py setup
python run.py up
python run.py health
python run.py demo
```

Команда up загружает модели и данные, затем строит индекс. Без NVIDIA с 8 ГиБ видеопамяти используйте python run.py up --cpu.

При успешном запуске health показывает 19 фрагментов, domain и llm равны true. [Демо](results/checks/final/demo.txt) показывает лимит Team 1024 МиБ со ссылкой, сбой INC-17, память о Linux в новом диалоге и одно обращение после двух подтверждений.

Повторная загрузка данных - python run.py seed, остановка - python run.py down.

## Проверка

```powershell
python run.py test
.venv\Scripts\python -m tools.check_delivery
.venv\Scripts\python -m nimbus.client chat d1 "Можно загрузить файл 1300 МиБ по нашему тарифу?"
.venv\Scripts\python -m nimbus.client chat d2 "Проверь T200"
```

[Тесты](tests/test_system.py) работают без внешнего ключа, check_delivery сверяет результаты и контрольные суммы. Первый запрос проверяет тариф через API и лимит по документу, второй получает отказ в доступе к чужому обращению.

## Оценка

На работающем стенде выполните команды из корня проекта с новым каталогом replays.

```powershell
python run.py dev --config baseline
python run.py eval --config baseline --out replays/baseline
python run.py eval --config candidate --out replays/candidate
foreach ($c in 1,4,8) {
    python run.py load --config baseline --concurrency $c --out "replays/load/$c"
}
.venv\Scripts\python -m scripts.audit replays
```

Заполните review.json по [рубрике](reports/RUBRIC.md) и повторите последнюю команду.

## Повтор основного эксперимента

Откройте второе окно PowerShell в корне проекта при запущенном стенде.

```powershell
.venv\Scripts\python tools/restore_protocol.py --version protocol
$env:NIMBUS_HOME = (Resolve-Path .local).Path
$env:NIMBUS_RAG_DIR = (Resolve-Path .models/rag).Path
Push-Location .local/protocol
foreach ($p in "baseline","candidate") {
    $env:CONFIG = $p
    ../../.venv/Scripts/python -m nimbus.evaluate eval --out "../../replays/first/$p"
}
$env:CONFIG = "baseline"
foreach ($c in 1,4,8) {
    ../../.venv/Scripts/python -m nimbus.evaluate load --concurrency $c --out "../../replays/first/load/$c"
}
Pop-Location
.venv\Scripts\python -m scripts.audit replays/first
```

В сдаваемых текстах тире заменены дефисами. Команда .venv\Scripts\python tools/restore_protocol.py --version recorded восстанавливает исходную пунктуацию данных и записей в .local/recorded и сверяет SHA-256.
