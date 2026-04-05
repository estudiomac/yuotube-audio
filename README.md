# adl — Audio Downloader & Splitter

CLI-утилита для скачивания аудио с YouTube и автоматической нарезки на отдельные треки по паузам между ними.

## Требования

- **Python 3.10+**
- **ffmpeg** и **ffprobe** — установлены системно и доступны в PATH
- **yt-dlp** — устанавливается через pip

## Установка

```bash
# Клонировать репозиторий
git clone <repo-url> && cd yuotube-audio

# Создать виртуальное окружение и установить зависимости
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Быстрый старт

```bash
source .venv/bin/activate

# Скачать и нарезать аудио с YouTube
python adl.py "https://www.youtube.com/watch?v=..."

# Нарезать локальный файл
python adl.py --no-download mix.m4a
```

Сегменты сохраняются в `out/YYYY-MM-DD/segment_001.m4a`, `segment_002.m4a` и т.д.

## Использование

```
python adl.py [URL] [опции]
```

### Основные опции

| Опция | Описание | По умолчанию |
|---|---|---|
| `URL` | Ссылка на YouTube-видео | — |
| `--no-download FILE` | Не скачивать, нарезать локальный файл | — |
| `-o`, `--output-dir DIR` | Базовая директория для результатов | `out` |
| `--audio-format FORMAT` | Формат аудио: `m4a`, `mp3`, `opus`, `best` | `m4a` |
| `--preset PRESET` | Пресет детекции пауз: `speech` или `music` | `speech` |
| `--dry-run` | Показать сегменты без нарезки | — |

### Настройка детекции пауз

| Опция | Описание | По умолчанию |
|---|---|---|
| `--silence-db DB` | Порог тишины в дБ (чем ближе к 0, тем больше пауз найдётся) | из пресета |
| `--min-silence-sec SEC` | Минимальная длительность паузы для разделения | из пресета |
| `--min-segment-sec SEC` | Отбросить сегменты короче указанной длительности | `0.5` |

### Пресеты

| Пресет | Порог (дБ) | Мин. пауза (сек) | Когда использовать |
|---|---|---|---|
| `speech` | -40 | 1.0 | Подкасты, лекции, речь |
| `music` | -30 | 0.4 | Миксы, альбомы, DJ-сеты |

Явные `--silence-db` и `--min-silence-sec` перекрывают значения пресета.

### Дополнительные опции

| Опция | Описание |
|---|---|
| `--reencode` | Перекодировать сегменты (точнее нарезка, но медленнее) |
| `--reencode-codec CODEC` | Кодек при `--reencode`: `aac`, `mp3`, `opus` (по умолчанию: `aac`) |
| `--keep-temp` | Сохранить полный скачанный файл как `download_full.<ext>` |

## Примеры

### Нарезка музыкального микса с YouTube

```bash
python adl.py "https://www.youtube.com/watch?v=abc123" --preset music
```

### Предпросмотр нарезки (без создания файлов)

```bash
python adl.py --no-download mix.m4a --preset music --dry-run
```

Вывод:
```
Output directory: out/2026-04-06
Dry run: 29 segment(s) would be created
   #       Start         End    Duration
────  ──────────  ──────────  ──────────
   1        0.00s      370.38s     370.38s
   2      370.38s      547.31s     176.93s
  ...
────  ──────────  ──────────  ──────────
             Total coverage:    5855.68s
```

### Тонкая настройка порога

```bash
# Более агрессивная нарезка (находит тихие моменты, не только полную тишину)
python adl.py --no-download mix.m4a --preset music --silence-db -25 --dry-run

# Менее агрессивная (только явные паузы)
python adl.py --no-download mix.m4a --preset music --silence-db -35 --dry-run
```

### Нарезка в MP3 с перекодированием

```bash
python adl.py "https://www.youtube.com/watch?v=abc123" \
  --preset music \
  --audio-format mp3 \
  --reencode \
  --reencode-codec mp3
```

## Структура выходных файлов

```
out/
└── 2026-04-06/
    ├── segment_001.m4a
    ├── segment_002.m4a
    ├── segment_003.m4a
    └── ...
```

- Для каждого запуска создаётся поддиректория с датой (`YYYY-MM-DD`)
- При повторном запуске в тот же день нумерация продолжается с первого свободного номера — существующие файлы не перезаписываются

## Как работает нарезка

1. Аудио анализируется фильтром `ffmpeg silencedetect` — находятся все интервалы тишины
2. Точка разреза ставится **посередине** каждого интервала тишины — это сохраняет fade out/fade in треков
3. Сегменты извлекаются параллельно (до 8 потоков) через stream copy (быстро) или перекодирование (`--reencode`, точнее)
