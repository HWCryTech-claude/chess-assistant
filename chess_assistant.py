#!/usr/bin/env python3
"""Chess Assistant с GUI: Stockfish + Maia + Selenium (chess.com / lichess).

Режимы: Самый умный, Пуля, Блиц, Жертвы (бриллиантовые ходы), Атакующий,
Человечный, Maia (человечный), Слабее (по Elo), Свой.

В режиме Maia обычные ходы берёт Maia (человекоподобный), а при мате
или опасной позиции переключается на Stockfish.

Окно: вкладки «Модули / Партия / Темы / Профили», карточки-переключатели с поиском.
Теория: значок «книга» и название дебюта работают для ЛЮБОГО известного дебюта,
а не только для выбранного в списке.
"""

from __future__ import annotations

import ctypes
import datetime
import json
import math
import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
import wave
import zipfile
import urllib.request
import urllib.error
import json as _json

import chess
import chess.engine
import chess.pgn
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from webdriver_manager.chrome import ChromeDriverManager

# под pythonw потоков вывода нет — подставляем заглушки, чтобы print/логи библиотек не падали
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# Windows: дочерние процессы (Stockfish, lc0, chromedriver) без чёрного окна консоли
CREATE_NO_WINDOW = 0x08000000


def _popen_kw() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def popen_engine(path):
    """Запускает UCI-движок без окна консоли."""
    return chess.engine.SimpleEngine.popen_uci(path, **_popen_kw())


def _relaunch_windowless() -> bool:
    """python.exe → перезапуск через pythonw.exe (без консоли / вкладки терминала)."""
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return False
    if os.environ.get("CHESS_ASSISTANT_CHILD"):
        return False
    exe = sys.executable
    if os.path.basename(exe).lower() != "python.exe":
        return False
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if not os.path.isfile(pyw):
        return False
    try:
        env = dict(os.environ, CHESS_ASSISTANT_CHILD="1")
        subprocess.Popen(
            [pyw, os.path.abspath(__file__), *sys.argv[1:]], env=env, close_fds=True,
            creationflags=0x00000008 | CREATE_NO_WINDOW,  # DETACHED_PROCESS
        )
        return True
    except Exception:
        return False


def _hide_own_console() -> None:
    """Если скрипт запущен двойным кликом (консоль только наша) — прячем её."""
    if sys.platform != "win32":
        return
    try:
        k32 = ctypes.windll.kernel32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        pids = (ctypes.c_uint * 8)()
        if k32.GetConsoleProcessList(pids, 8) <= 1:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass

# ----------------------------------------------------------------- настройки

CONFIG = {
    "stockfish": "",              # пусто = найдёт/скачает сам
    "maia": "",                 # путь к lc0.exe (пусто = автопоиск рядом с весами / в PATH)
    "maia_weights": "",         # пусто = подберёт по Elo (скачает сам)
    "maia_elo": 1900,           # целевой Elo Maia (для Maia3 / SelfElo)
    "use_maia": True,           # True в режиме Maia
    "auto_play": True,
    "hint_arrows": True,        # режим подсказок: рисовать стрелки лучших ходов на доске
    "hint_lines": 3,            # сколько вариантов показывать (1–5)
    "hint_time": 1.5,           # сек Stockfish на подсказку (первая стрелка появляется почти сразу)
    "premove": True,            # ставить премув, пока ходит соперник
    "premove_safe": True,       # только если ответ годится против нескольких ходов соперника
    "premove_time": 0.15,       # сек Stockfish на каждый расчёт премува
    "premove_alts": 3,          # сколько ходов соперника проверяем
    "premove_margin": 150,      # какие ходы соперника считаем «вероятными» (сотые пешки от лучшего)
    "premove_depth": 2,         # сколько премувов подряд (1–3), цепочки — только chess.com
    "premove_tol": 60,         # допустимая потеря нашего ответа против запасных ходов соперника
    "lowtime_premove": True,    # цейтнот: когда на часах мало времени — ходить только премувами
    "lowtime_sec": 1.5,         # порог цейтнота, сек
    "lowtime_fallback": True,   # если премув не сыграл — сделать мгновенный ход, чтобы не упал флаг
    "any_position": True,       # играть с любой позиции на доске, а не только с начальной
    "mode": "Maia (быстрый)",
    "style": "maia",            # best | sacrifice | aggressive | human | maia
    "elo": 2550,
    "skill_level": 11,
    "full_strength": True,
    "multipv": 1,
    "tolerance": 80,            # допустимая потеря оценки (сотые пешки) для жертв/атаки
    "human_randomness": 0,
    "blunder_chance": 0,
    "min_think": 0.05,
    "max_think": 0.25,
    "analyse_time": 0.35,
    "fast_poll": True,
    "site": "chess.com",
    "browser": "",
    "offset_from_center": True,
    "opening": "",
    "human_pacing": False,
    "auto_start": True,
    "sound_on": True,
    "mate_sound_on": True,      # звук, когда Stockfish находит мат в N
    "mate_sound": "",           # свой файл (wav/mp3); пусто = встроенный
    "brilliant_sound": "",
    "move_badges": True,        # значок оценки у КАЖДОГО хода (★ ! ✓ ?! ? ??); перед матом — только «#»
    "badge_time": 0.12,         # сек Stockfish на оценку хода для значка (точность значков)
    "target_accuracy": 100,     # целевая точность игры, 1–100 (как в отчёте); 100 = играть как обычно
    "great_gap": 12,            # «Сильный ход»: лучший ход, а второй хуже на столько % винрейта
    "auto_report": True,
    "report_time": 0.4,
    # Пороги переключения Maia → Stockfish (оценка в сотых пешки с нашей стороны)
    "danger_cp": -200,          # ниже — «опасно», берём Stockfish
    "mate_check_time": 0.2,     # быстрая проверка Stockfish (мат / опасность / зевок Maia)
    "maia_tolerance": 70,       # макс. потеря оценки (сотые пешки), которую прощаем ходу Maia
    "maia_win_material": 5,     # Stockfish включается, если можно выиграть столько материала (5 ладья, 9 ферзь)
    "maia_sf_mpv": 4,           # сколько кандидатов смотрит Stockfish при проверке
    "theme": "Новый год",       # тема оформления
    "custom_theme": {},         # настройки темы «Своя» (редактор темы)
    "theory_any": True,         # значок «книга» для ХОДА ИЗ ЛЮБОГО известного дебюта, а не только выбранного
    "show_opening": True,       # показывать название дебюта и момент выхода из теории
    "book_adapt": False,        # соперник свернул с выбранной линии → перейти на другой дебют из книги
    "blunder_guard": True,      # перепроверить выбранный ход и не играть явный зевок
    "eval_bar": True,           # шкала преимущества в окне
    "topmost": False,           # окно поверх остальных
    "compact": False,           # компактный вид: без анимированной шапки
    "profiles": {},             # свои профили настроек
    "last_tab": "modules",
}

PRESETS = {
    "Maia (быстрый)": dict(
        style="maia", full_strength=True, analyse_time=0.35, multipv=1,
        min_think=0.05, max_think=0.25, human_randomness=0, blunder_chance=0,
        fast_poll=True, human_pacing=False, use_maia=True,
    ),
    "Самый умный": dict(
        style="best", full_strength=True, analyse_time=3.0, multipv=1,
        min_think=0.5, max_think=1.5, human_randomness=0, blunder_chance=0,
        fast_poll=False, use_maia=False,
    ),
    "Пуля": dict(
        style="best", full_strength=True, analyse_time=0.12, multipv=1,
        min_think=0.0, max_think=0.1, human_randomness=0, blunder_chance=0,
        fast_poll=True, use_maia=False,
    ),
    "Блиц": dict(
        style="best", full_strength=True, analyse_time=0.5, multipv=1,
        min_think=0.1, max_think=0.4, human_randomness=0, blunder_chance=0,
        fast_poll=True, use_maia=False,
    ),
    "Жертвы (бриллиантовые)": dict(
        style="sacrifice", full_strength=True, analyse_time=3.0, multipv=6,
        tolerance=80, min_think=0.5, max_think=1.5, human_randomness=0,
        blunder_chance=0, fast_poll=False, use_maia=False,
    ),
    "Атакующий": dict(
        style="aggressive", full_strength=True, analyse_time=1.5, multipv=5,
        tolerance=60, min_think=0.4, max_think=1.2, human_randomness=0,
        blunder_chance=0, fast_poll=False, use_maia=False,
    ),
    "Человечный": dict(
        style="human", full_strength=False, elo=2000, analyse_time=1.0,
        multipv=4, human_randomness=0.35, blunder_chance=0.0,
        min_think=0.8, max_think=2.5, fast_poll=False, human_pacing=True,
        use_maia=False,
    ),
    "Maia (человечный)": dict(
        style="maia", full_strength=True, analyse_time=0.8, multipv=1,
        min_think=0.6, max_think=2.0, human_randomness=0, blunder_chance=0,
        fast_poll=False, human_pacing=True, use_maia=True,
    ),
    "Слабее (по Elo)": dict(
        style="human", full_strength=False, elo=1800, analyse_time=1.0,
        multipv=4, human_randomness=0.3, blunder_chance=0.0,
        min_think=1.0, max_think=3.0, fast_poll=False, use_maia=False,
    ),
}
MODE_NAMES = list(PRESETS) + ["Свой"]


def _op(kind: str, color: str, *lines: str) -> dict:
    return {"kind": kind, "color": color, "lines": list(lines)}


# kind: gambit | defense, color: w | b. Линии — SAN без номеров ходов.
OPENINGS = {
    # ---------------- гамбиты за белых
    "Алиен (Alien Gambit)": _op(
        "gambit", "w",
        "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Nf6 Ng5 h6 Nxf7",
        "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Nf6 Ng5 Bf5 Bc4 e6 Qe2",
    ),
    "Королевский гамбит": _op(
        "gambit", "w",
        "e4 e5 f4 exf4 Nf3 g5 h4 g4 Ne5",
        "e4 e5 f4 exf4 Nf3 Be7 Bc4 Nf6 e5 Ng4 O-O",
        "e4 e5 f4 d5 exd5 e4 d3 Nf6 dxe4 Nxe4 Nf3",
    ),
    "Гамбит Эванса": _op(
        "gambit", "w",
        "e4 e5 Nf3 Nc6 Bc4 Bc5 b4 Bxb4 c3 Ba5 d4 exd4 O-O d6 cxd4 Bb6 Nc3",
    ),
    "Датский гамбит": _op(
        "gambit", "w",
        "e4 e5 d4 exd4 c3 dxc3 Bc4 cxb2 Bxb2 d5 Bxd5 Nf6",
    ),
    "Ферзевый гамбит": _op(
        "gambit", "w",
        "d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O Nf3",
        "d4 d5 c4 dxc4 Nf3 Nf6 e3 e6 Bxc4 c5 O-O a6",
        "d4 d5 c4 c6 Nf3 Nf6 Nc3 e6 e3 Nbd7 Bd3 dxc4 Bxc4 b5 Bd3",
    ),
    "Гамбит Смита-Морра": _op(
        "gambit", "w",
        "e4 c5 d4 cxd4 c3 dxc3 Nxc3 Nc6 Nf3 d6 Bc4 e6 O-O Nf6 Qe2 Be7 Rd1",
    ),
    "Венский гамбит": _op(
        "gambit", "w",
        "e4 e5 Nc3 Nf6 f4 d5 fxe5 Nxe4 Nf3 Be7 d4 O-O Bd3 f5 exf6 Bxf6 O-O",
    ),
    # ---------------- гамбиты за чёрных
    "Будапештский гамбит": _op(
        "gambit", "b",
        "d4 Nf6 c4 e5 dxe5 Ng4 Bf4 Nc6 Nf3 Bb4+ Nbd2 Qe7",
    ),
    "Латышский гамбит": _op(
        "gambit", "b",
        "e4 e5 Nf3 f5 Nxe5 Qf6 d4 d6 Nc4 fxe4 Nc3 Qg6",
    ),
    "Гамбит Энглунда": _op(
        "gambit", "b",
        "d4 e5 dxe5 Nc6 Nf3 Qe7 Bf4 Qb4+ Bd2 Qxb2 Bc3 Bb4",
    ),
    "Контргамбит Альбина": _op(
        "gambit", "b",
        "d4 d5 c4 e5 dxe5 d4 Nf3 Nc6 g3 Be6 Nbd2 Qd7",
    ),
    "Контргамбит Фалькбера": _op(
        "gambit", "b",
        "e4 e5 f4 d5 exd5 e4 d3 Nf6 dxe4 Nxe4 Nf3 Bc5",
    ),
    "Гамбит Бенко": _op(
        "gambit", "b",
        "d4 Nf6 c4 c5 d5 b5 cxb5 a6 bxa6 Bxa6 Nc3 d6 e4 Bxf1 Kxf1 g6",
    ),
    # ---------------- защиты за чёрных
    "Сицилианская (Найдорф)": _op(
        "defense", "b",
        "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be3 e5 Nb3 Be6",
    ),
    "Французская": _op(
        "defense", "b",
        "e4 e6 d4 d5 Nc3 Nf6 Bg5 Be7 e5 Nfd7 Bxe7 Qxe7 f4 O-O Nf3 c5",
        "e4 e6 d4 d5 e5 c5 c3 Nc6 Nf3 Qb6 a3 c4",
        "e4 e6 d4 d5 Nd2 Nf6 e5 Nfd7 Bd3 c5 c3 Nc6 Ne2 cxd4 cxd4 f6",
    ),
    "Каро-Канн": _op(
        "defense", "b",
        "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Bf5 Ng3 Bg6 h4 h6 Nf3 Nd7 h5 Bh7 Bd3 Bxd3 Qxd3 e6",
        "e4 c6 d4 d5 exd5 cxd5 c4 Nf6 Nc3 e6 Nf3 Be7",
    ),
    "Скандинавская": _op(
        "defense", "b",
        "e4 d5 exd5 Qxd5 Nc3 Qa5 d4 Nf6 Nf3 c6 Bc4 Bf5 Bd2 e6 Qe2 Bb4",
    ),
    "Пирц-Уфимцев": _op(
        "defense", "b",
        "e4 d6 d4 Nf6 Nc3 g6 Nf3 Bg7 Be2 O-O O-O c6",
    ),
    "Защита Алёхина": _op(
        "defense", "b",
        "e4 Nf6 e5 Nd5 d4 d6 Nf3 Bg4 Be2 e6 O-O Be7 h3 Bh5",
    ),
    "Староиндийская": _op(
        "defense", "b",
        "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5 O-O Nc6",
    ),
    "Нимцо-индийская": _op(
        "defense", "b",
        "d4 Nf6 c4 e6 Nc3 Bb4 e3 O-O Bd3 d5 Nf3 c5 O-O Nc6",
    ),
    "Защита Грюнфельда": _op(
        "defense", "b",
        "d4 Nf6 c4 g6 Nc3 d5 cxd5 Nxd5 e4 Nxc3 bxc3 Bg7 Nf3 c5 Rb1 O-O",
    ),
    "Славянская": _op(
        "defense", "b",
        "d4 d5 c4 c6 Nf3 Nf6 Nc3 dxc4 a4 Bf5 e3 e6 Bxc4 Bb4 O-O Nbd7",
    ),
    "Отказанный ферзевый гамбит": _op(
        "defense", "b",
        "d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O Nf3 h6 Bh4 b6",
    ),
    "Голландская": _op(
        "defense", "b",
        "d4 f5 g3 Nf6 Bg2 e6 Nf3 Be7 O-O O-O c4 d6",
    ),
    "Защита Петрова": _op(
        "defense", "b",
        "e4 e5 Nf3 Nf6 Nxe5 d6 Nf3 Nxe4 d4 d5 Bd3 Nc6 O-O Be7 c4 Nb4 Be2 O-O Nc3 Bf5",
    ),
    "Берлинская защита": _op(
        "defense", "b",
        "e4 e5 Nf3 Nc6 Bb5 Nf6 O-O Nxe4 d4 Nd6 Bxc6 dxc6 dxe5 Nf5 Qxd8+ Kxd8",
    ),
}

OPEN_TYPES = {"none": "Без книги", "gambit": "Гамбит", "defense": "Защита"}
KIND_BY_LABEL = {label: kind for kind, label in OPEN_TYPES.items()}


def opening_label(name: str) -> str:
    op = OPENINGS.get(name)
    if not op:
        return ""
    return f"{name} — {'белые' if op['color'] == 'w' else 'чёрные'}"


def opening_key(label: str) -> str:
    for name in OPENINGS:
        if opening_label(name) == label:
            return name
    return ""


# ------------------------------------------------ общая теория (значок «книга», название дебюта)
# Линии нужны ТОЛЬКО для распознавания: бот по ним не обязан играть. SAN без номеров ходов.
# Порядок важен: позиции получают имя от первой линии, которая через них прошла,
# поэтому общие названия стоят раньше частных.
THEORY_LINES = [
    # ---- первые ходы
    ("Королевский пешечный дебют", "e4"),
    ("Ферзевый пешечный дебют", "d4"),
    ("Английское начало", "c4"),
    ("Дебют Рети", "Nf3"),
    ("Дебют Бёрда", "f4"),
    ("Дебют Ларсена", "b3"),
    ("Дебют Гроба", "g4"),
    ("Староиндийская атака", "g3"),
    # ---- 1.e4
    ("Открытая игра", "e4 e5"),
    ("Сицилианская защита", "e4 c5"),
    ("Французская защита", "e4 e6"),
    ("Защита Каро-Канн", "e4 c6"),
    ("Скандинавская защита", "e4 d5"),
    ("Защита Пирца-Уфимцева", "e4 d6"),
    ("Защита Алёхина", "e4 Nf6"),
    ("Современная защита", "e4 g6"),
    ("Открытая игра", "e4 e5 Nf3"),
    ("Испанская партия", "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O"),
    ("Испанская партия", "e4 e5 Nf3 Nc6 Bb5 Nf6 O-O"),
    ("Испанская партия · Закрытый вариант", "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Na5 Bc2 c5 d4 Qc7"),
    ("Испанская партия · Открытый вариант", "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Nxe4 d4 b5 Bb3 d5 dxe5 Be6 c3 Bc5"),
    ("Испанская партия · Обмен", "e4 e5 Nf3 Nc6 Bb5 a6 Bxc6 dxc6 O-O f6 d4 exd4 Nxd4 c5 Nb3 Qxd1 Rxd1 Bg4"),
    ("Испанская партия · Защита Шлимана", "e4 e5 Nf3 Nc6 Bb5 f5 Nc3 fxe4 Nxe4 d5"),
    ("Итальянская партия", "e4 e5 Nf3 Nc6 Bc4"),
    ("Итальянская партия · Джуоко пьяно", "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 d3 d6 O-O O-O Re1 a6 Bb3 Ba7 h3 h6 Nbd2 Re8 Nf1 Be6"),
    ("Защита двух коней", "e4 e5 Nf3 Nc6 Bc4 Nf6 Ng5 d5 exd5 Na5 Bb5 c6 dxc6 bxc6 Be2 h6 Nf3 e4 Ne5 Bd6"),
    ("Шотландская партия", "e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Nf6 Nxc6 bxc6 e5 Qe7 Qe2 Nd5 c4 Ba6"),
    ("Шотландская партия", "e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Bc5 Be3 Qf6 c3 Nge7 Bc4 O-O O-O Bb6"),
    ("Партия четырёх коней", "e4 e5 Nf3 Nc6 Nc3 Nf6 Bb5 Bb4 O-O O-O d3 Bxc3 bxc3 d6 Bg5 Qe7 Re1 Nd8 d4 Ne6"),
    ("Партия четырёх коней", "e4 e5 Nf3 Nc6 Nc3 Nf6 d4 exd4 Nxd4 Bb4 Nxc6 bxc6 Bd3 d5 exd5 cxd5 O-O O-O"),
    ("Защита Филидора", "e4 e5 Nf3 d6 d4 Nf6 Nc3 Nbd7 Bc4 Be7 O-O O-O Re1 c6"),
    ("Игра слона", "e4 e5 Bc4 Nf6 d3 c6 Nf3 d5 Bb3 Bd6 Nc3"),
    # ---- сицилианская
    ("Сицилианская защита · Открытая", "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3"),
    ("Сицилианская · Дракон", "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be3 Bg7 f3 O-O Qd2 Nc6 Bc4 Bd7 O-O-O Rc8 Bb3 Ne5"),
    ("Сицилианская · Шевенингенская", "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 e6 Be2 a6 O-O Be7 f4 O-O Kh1 Qc7 a4 Nc6"),
    ("Сицилианская · Свешникова", "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6 Nc3 e5 Ndb5 d6 Bg5 a6 Na3 b5 Nd5 Be7"),
    ("Сицилианская · Ришара-Раузера", "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6 Nc3 d6 Bg5 e6 Qd2 a6 O-O-O Bd7 f4 b5"),
    ("Сицилианская · Тайманова", "e4 c5 Nf3 e6 d4 cxd4 Nxd4 Nc6 Nc3 Qc7 Be3 a6 Qd2 Nf6 O-O-O Bb4"),
    ("Сицилианская · Паульсена", "e4 c5 Nf3 e6 d4 cxd4 Nxd4 a6 Bd3 Nf6 O-O Qc7 Qe2 d6 c4 g6"),
    ("Сицилианская · Алапина", "e4 c5 c3 Nf6 e5 Nd5 d4 cxd4 Nf3 Nc6 cxd4 d6 Bc4 Nb6 Bb3 dxe5 Nxe5"),
    ("Сицилианская · Алапина", "e4 c5 c3 d5 exd5 Qxd5 d4 Nf6 Nf3 e6 Be2 cxd4 cxd4 Nc6"),
    ("Сицилианская · Закрытая", "e4 c5 Nc3 Nc6 g3 g6 Bg2 Bg7 d3 d6 f4 e6 Nf3 Nge7 O-O O-O"),
    ("Сицилианская · Московский вариант", "e4 c5 Nf3 d6 Bb5+ Bd7 Bxd7+ Qxd7 c4 Nc6 Nc3 Nf6 O-O g6 d4 cxd4 Nxd4 Bg7"),
    # ---- французская / Каро-Канн / прочие
    ("Французская · Винаве", "e4 e6 d4 d5 Nc3 Bb4 e5 c5 a3 Bxc3+ bxc3 Ne7 Qg4 Qc7 Qxg7 Rg8 Qxh7 cxd4 Ne2 Nbc6 f4 Bd7"),
    ("Французская · Обменный вариант", "e4 e6 d4 d5 exd5 exd5 Nf3 Nf6 Bd3 Bd6 O-O O-O Bg5 Bg4"),
    ("Французская · Тарраша", "e4 e6 d4 d5 Nd2 c5 exd5 exd5 Ngf3 Nc6 Bb5 Bd6 dxc5 Bxc5 O-O Nge7"),
    ("Каро-Канн · Вариант продвижения", "e4 c6 d4 d5 e5 Bf5 Nf3 e6 Be2 c5 Be3 cxd4 Nxd4 Nd7"),
    ("Каро-Канн · Два коня", "e4 c6 Nc3 d5 Nf3 dxe4 Nxe4 Bf5 Ng3 Bg6 h4 h6 Ne5 Bh7"),
    ("Современная защита", "e4 g6 d4 Bg7 Nc3 d6 Nf3 Nf6 Be2 O-O O-O"),
    # ---- 1.d4
    ("Ферзевый гамбит", "d4 d5 c4"),
    ("Закрытая игра", "d4 d5 Nf3 Nf6"),
    ("Индийская защита", "d4 Nf6"),
    ("Голландская защита", "d4 f5"),
    ("Лондонская система", "d4 d5 Bf4 Nf6 e3 e6 Nf3 c5 c3 Nc6 Nbd2 Bd6 Bg3 O-O Bd3"),
    ("Лондонская система", "d4 Nf6 Bf4 g6 e3 Bg7 Nf3 O-O h3 d6 Be2 Nbd7 O-O"),
    ("Система Колле", "d4 d5 Nf3 Nf6 e3 e6 Bd3 c5 b3 Nc6 O-O Bd6 Bb2 O-O Nbd2"),
    ("Атака Тромповского", "d4 Nf6 Bg5 Ne4 Bf4 d5 e3 c5 Bd3"),
    ("Катталанское начало", "d4 Nf6 c4 e6 g3 d5 Bg2 Be7 Nf3 O-O O-O dxc4 Qc2 a6 Qxc4 b5 Qc2 Bb7 Bd2"),
    ("Ферзевый гамбит · Меран", "d4 d5 c4 c6 Nf3 Nf6 Nc3 e6 e3 Nbd7 Bd3 dxc4 Bxc4 b5 Bd3 a6 e4 c5"),
    ("Староиндийская · Классическая", "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5 O-O Nc6 d5 Ne7"),
    ("Защита Бенони", "d4 Nf6 c4 c5 d5 e6 Nc3 exd5 cxd5 d6 e4 g6 Nf3 Bg7 Be2 O-O O-O Re8"),
    ("Ферзевоиндийская защита", "d4 Nf6 c4 e6 Nf3 b6 g3 Bb7 Bg2 Be7 O-O O-O Nc3 Ne4 Qc2 Nxc3 Qxc3 c5"),
    # ---- фланговые
    ("Английское начало · Королевский вариант", "c4 e5 Nc3 Nf6 Nf3 Nc6 g3 d5 cxd5 Nxd5 Bg2 Nb6 O-O Be7 d3 O-O"),
    ("Английское начало · Симметричный вариант", "c4 c5 Nf3 Nf6 Nc3 Nc6 g3 g6 Bg2 Bg7 O-O O-O d4 cxd4 Nxd4 Nxd4 Qxd4 d6"),
    ("Дебют Рети", "Nf3 d5 g3 Nf6 Bg2 c6 O-O Bg4 d3 Nbd7 Nbd2 e6 e4 Be7"),
    ("Староиндийская атака", "Nf3 d5 g3 Nf6 Bg2 e6 O-O Be7 d3 O-O Nbd2 c5 e4 Nc6 Re1 b5"),
    ("Дебют Бёрда", "f4 d5 Nf3 Nf6 e3 g6 Be2 Bg7 O-O O-O d3 c5"),
    ("Дебют Ларсена", "b3 e5 Bb2 Nc6 e3 d5 Bb5 Bd6 Nf3 f6"),
]

_THEORY: dict[str, str] = {}
_THEORY_READY = [False]


def _build_theory() -> None:
    """Индекс «позиция → название дебюта» из THEORY_LINES и всех линий OPENINGS (обе стороны)."""
    if _THEORY_READY[0]:
        return
    _THEORY_READY[0] = True
    sources = list(THEORY_LINES)
    for opname, op in OPENINGS.items():
        sources += [(opname, line) for line in op["lines"]]
    for opname, text in sources:
        b = chess.Board()
        for san in text.split():
            try:
                b.push_san(san)
            except Exception:  # noqa: BLE001 — битая линия: просто обрезаем
                break
            _THEORY.setdefault(b.epd(), opname)


# --- большая база дебютов (lichess chess-openings, ~3500 линий): скачивается один раз и кэшируется.
# Встроенные линии выше остаются запасным вариантом, если интернета нет.
ECO_BASE = "https://raw.githubusercontent.com/lichess-org/chess-openings/master/"
ECO_FILES = ("a.tsv", "b.tsv", "c.tsv", "d.tsv", "e.tsv")
_ECO_STATE = {"started": False, "loaded": 0}


def _eco_dir() -> str:
    return os.path.join(DATA_DIR, "eco")


def _eco_read_file(name: str) -> str | None:
    """Текст tsv из кэша; если нет — скачивает. None, если не вышло."""
    path = os.path.join(_eco_dir(), name)
    if not os.path.isfile(path):
        try:
            os.makedirs(_eco_dir(), exist_ok=True)
            data = _http_get(ECO_BASE + name, timeout=20)
            tmp = path + ".part"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            log(f"База дебютов: не скачался {name}: {exc}")
            return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:  # noqa: BLE001
        return None


def _load_eco() -> None:
    """Дополняет индекс теории названиями из ECO-базы (позиции, которых ещё нет в индексе)."""
    _build_theory()
    entries: list[tuple[str, list[str]]] = []
    for fname in ECO_FILES:
        text = _eco_read_file(fname)
        if not text:
            continue
        for row in text.splitlines()[1:]:
            parts = row.split("\t")
            if len(parts) < 3:
                continue
            sans = [t for t in parts[2].split() if not t.rstrip(".").isdigit()]
            if sans:
                entries.append((parts[1].strip(), sans))
    if not entries:
        log("База дебютов не загружена — работает только встроенный список линий.")
        return
    entries.sort(key=lambda e: len(e[1]))    # короткие линии первыми: позиция получает своё точное имя
    idx: dict[str, str] = {}
    for name, sans in entries:
        b = chess.Board()
        for san in sans:
            try:
                b.push_san(san)
            except Exception:  # noqa: BLE001
                break
            idx.setdefault(b.epd(), name)
    added = 0
    for k, nm in idx.items():
        if k not in _THEORY:          # свои (русские) названия и выбранный дебют не затираем
            _THEORY[k] = nm
            added += 1
    _ECO_STATE["loaded"] = len(idx)
    log(f"База дебютов: {len(entries)} линий, {len(idx)} позиций (+{added} новых к встроенным).")


def start_theory_loading() -> None:
    """Фоновая загрузка большой базы дебютов (один раз за запуск)."""
    if _ECO_STATE["started"]:
        return
    _ECO_STATE["started"] = True

    def run() -> None:
        try:
            _load_eco()
        except Exception as exc:  # noqa: BLE001
            log("База дебютов не загрузилась:", exc)

    threading.Thread(target=run, daemon=True).start()


def theory_name(board: chess.Board) -> str | None:
    """Название дебюта, если позиция на доске — известная теория (учитывает транспозиции)."""
    try:
        _build_theory()
        if board.root().fen() != chess.STARTING_FEN:   # партия не с начальной позиции
            return None
        return _THEORY.get(board.epd())
    except Exception:  # noqa: BLE001
        return None


def is_theory_move(board_before: chess.Board, move: chess.Move) -> bool:
    """Ход ведёт в известную теоретическую позицию (любой дебют из базы)."""
    try:
        after = board_before.copy()
        after.push(move)
    except Exception:  # noqa: BLE001
        return False
    return theory_name(after) is not None


def _theory_badge(board_before: chess.Board, move: chess.Move) -> bool:
    return bool(CONFIG.get("theory_any", True)) and is_theory_move(board_before, move)

STYLE_LABELS = {
    "best": "Лучший ход",
    "sacrifice": "Жертвы (бриллиантовые)",
    "aggressive": "Атака",
    "human": "Слабее (по Elo)",
    "maia": "Maia (человечный)",
}
STYLE_BY_LABEL = {v: k for k, v in STYLE_LABELS.items()}

def _app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _bundle_dir() -> str:
    return getattr(sys, "_MEIPASS", _app_dir())


# Куда скачиваются движки, если их нет (работает и для exe)
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ChessAssistant")
ENGINES_DIR = os.path.join(DATA_DIR, "engines")
# Где ищем готовые движки: внутри exe, рядом с exe/скриптом, в папке загрузки
ENGINE_SEARCH_DIRS = [
    os.path.join(_bundle_dir(), "engines"),
    os.path.join(_app_dir(), "engines"),
    ENGINES_DIR,
]

SETTINGS_FILE = os.path.join(_app_dir(), "chess_assistant_settings.json")

START_PIECES = {
    chess.square_name(sq): piece.symbol()
    for sq, piece in chess.Board().piece_map().items()
}

PROMO_NAME = {
    chess.QUEEN: "queen",
    chess.ROOK: "rook",
    chess.BISHOP: "bishop",
    chess.KNIGHT: "knight",
}

PIECE_VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}

# ----------------------------------------------------- связь воркера и окна

UI: "queue.Queue[tuple]" = queue.Queue()
STOP = threading.Event()
GO = threading.Event()
RECONF = threading.Event()
REPORT_REQ = threading.Event()
QUIT = threading.Event()
ENGINE_PATH = [""]
ENGINE_REF = [None]    # актуальный Stockfish (меняется при перезапуске после сбоя)
MAIA_W_AUTO = [""]
MAIA_APPLIED = [None]   # (веса, elo), с которыми сейчас настроена Maia   # веса, подобранные автоматически под Elo (не сохраняются в настройки)
_last_state = [""]


def log(*parts: object) -> None:
    UI.put(("log", " ".join(str(p) for p in parts)))


def set_state(text: str) -> None:
    if text != _last_state[0]:
        _last_state[0] = text
        UI.put(("state", text))


def nap(sec: float) -> None:
    end = time.time() + sec
    while not STOP.is_set():
        left = end - time.time()
        if left <= 0:
            return
        time.sleep(min(0.05, left))


# --------------------------------------------------------------- чтение доски

READ_JS = r"""
const kind = arguments[0];

function largest(nodes) {
  let best = null, area = 0;
  for (const n of nodes) {
    const r = n.getBoundingClientRect();
    const a = r.width * r.height;
    if (a > area && r.width > 80) { area = a; best = n; }
  }
  return best;
}
function skip(cls) {
  return /\bghost\b|\bpremove\b|\bhint\b|\bfade\b/.test(cls);
}

if (kind === "chess.com") {
  // Новая вёрстка /game/…: wc-chess-board есть, но фигуры часто лежат рядом
  // (в #board-layout-chessboard), а не внутри тега доски. Тень может отсутствовать.
  function visualBoard() {
    const nodes = [...document.querySelectorAll(
      "wc-chess-board, chess-board, #board-layout-chessboard .board"
    )];
    const square = [];
    for (const n of nodes) {
      const r = n.getBoundingClientRect();
      if (r.width > 80 && r.height > 80 && Math.abs(r.width - r.height) < r.width * 0.22) square.push(n);
    }
    return largest(square.length ? square : nodes);
  }
  const board = visualBoard();
  if (!board) return null;
  const br = board.getBoundingClientRect();
  const bsq = br.width / 8;
  if (!(bsq > 5)) return null;

  const seen = new Set();
  const pieces = [];
  function take(list) {
    for (const el of list) {
      if (!el || seen.has(el)) continue;
      seen.add(el);
      pieces.push(el);
    }
  }
  const host = document.querySelector("wc-chess-board, chess-board");
  if (host) {
    if (host.shadowRoot) take(host.shadowRoot.querySelectorAll(".piece"));
    take(host.querySelectorAll(".piece"));
  }
  const layout = document.querySelector("#board-layout-chessboard");
  if (layout) take(layout.querySelectorAll(".piece"));
  take(board.querySelectorAll(".piece"));
  if (pieces.length < 2) take(document.querySelectorAll(".piece"));

  function clsOf(el) {
    return String(typeof el.className === "string" ? el.className : (el.getAttribute("class") || ""));
  }
  function identity(el, cls) {
    let color = null, type = null;
    const pm = cls.match(/\b([wb])([pnbrqk])\b/i);
    if (pm) { color = pm[1].toLowerCase(); type = pm[2].toLowerCase(); }
    const dp = el.getAttribute("data-piece") || el.getAttribute("data-piecetype") || "";
    const dm = String(dp).match(/([wb])([pnbrqk])/i);
    if (dm) { color = dm[1].toLowerCase(); type = dm[2].toLowerCase(); }
    if (!type) {
      const named = cls.match(/\b(white|black)\b[\s_-]*(pawn|knight|bishop|rook|queen|king)\b/i);
      if (named) {
        color = named[1].toLowerCase()[0];
        type = {pawn:"p", knight:"n", bishop:"b", rook:"r", queen:"q", king:"k"}[named[2].toLowerCase()];
      }
    }
    if (!type) {
      const bg = (el.style && el.style.backgroundImage) || "";
      const bm = bg.match(/([wb])([pnbrqk])(?:\.|_|\-)/i);
      if (bm) { color = bm[1].toLowerCase(); type = bm[2].toLowerCase(); }
    }
    if (!color || !type) return null;
    return {color: color, type: type};
  }
  function squareClass(cls) {
    const sm = cls.match(/\bsquare-(\d)(\d)\b/);
    if (!sm) {
      const al = cls.match(/\bsquare-([a-h])([1-8])\b/i);
      if (!al) return null;
      const f = al[1].toLowerCase().charCodeAt(0) - 97;
      return {key: al[1].toLowerCase() + al[2], f: f, r: parseInt(al[2], 10) - 1};
    }
    const file = "abcdefgh"[parseInt(sm[1], 10) - 1];
    return file ? {key: file + sm[2], f: parseInt(sm[1], 10) - 1, r: parseInt(sm[2], 10) - 1} : null;
  }
  function inside(el) {
    const pr = el.getBoundingClientRect();
    if (pr.width < bsq * 0.35 || pr.height < bsq * 0.35) return null;
    const cx = pr.left + pr.width / 2, cy = pr.top + pr.height / 2;
    if (cx < br.left - 2 || cx > br.right + 2 || cy < br.top - 2 || cy > br.bottom + 2) return null;
    return {cc: Math.floor((cx - br.left) / bsq), rw: Math.floor((cy - br.top) / bsq), pr: pr};
  }

  const rows = [];
  for (const el of pieces) {
    const cls = clsOf(el);
    if (skip(cls)) continue;
    const id = identity(el, cls);
    if (!id) continue;
    const sq = squareClass(cls);
    const ds = el.getAttribute("data-square") || "";
    const dataKey = /^[a-h][1-8]$/i.test(ds) ? ds.toLowerCase() : null;
    const box = inside(el);
    if (!sq && !dataKey && !box) continue;
    rows.push({id: id, sq: sq, dataKey: dataKey, box: box});
  }
  if (rows.length < 2) return null;

  let flipped = !!(
    (host && (host.classList.contains("flipped") || host.flipped === true)) ||
    board.classList.contains("flipped") || board.flipped === true
  );
  let vn = 0, vf = 0;
  for (const row of rows) {
    if (!row.sq || !row.box) continue;
    const cc = row.box.cc, rw = row.box.rw;
    if (cc === row.sq.f && rw === 7 - row.sq.r) vn++;
    else if (cc === 7 - row.sq.f && rw === row.sq.r) vf++;
  }
  if (vn + vf >= 4 && vn !== vf) flipped = vf > vn;
  if (vn + vf < 4) {
    const coords = board.querySelectorAll(".coordinate, .coords, [class*='coordinate']");
    for (const c of coords) {
      const t = (c.textContent || "").trim();
      if (t !== "1" && t !== "8") continue;
      const r = c.getBoundingClientRect();
      const low = r.top > br.top + br.height * 0.55;
      flipped = t === "1" ? !low : low;
      break;
    }
  }

  const map = {};
  for (const row of rows) {
    let key = row.dataKey || (row.sq && row.sq.key) || null;
    if (!key && row.box) {
      const cc = row.box.cc, rw = row.box.rw;
      if (cc < 0 || cc > 7 || rw < 0 || rw > 7) continue;
      const file = flipped ? 7 - cc : cc;
      const rank = flipped ? rw : 7 - rw;
      key = "abcdefgh"[file] + String(rank + 1);
    }
    if (!key || map[key]) continue;
    map[key] = row.id.color === "w" ? row.id.type.toUpperCase() : row.id.type;
  }
  if (Object.keys(map).length < 2) return null;
  return {map: map, flipped: flipped};
}

const board = largest(document.querySelectorAll("cg-board"));
if (!board) return null;
const wrap = board.closest(".cg-wrap") || board.parentElement;
if ((wrap && wrap.classList.contains("anim")) || board.classList.contains("anim")) return null;
const flipped = !!(wrap && /\borientation-black\b/.test(wrap.className));
const rect = board.getBoundingClientRect();
const sq = rect.width / 8;
if (!sq || sq < 5) return null;
const map = {};
const names = {pawn:"p", knight:"n", bishop:"b", rook:"r", queen:"q", king:"k"};
for (const el of board.querySelectorAll("piece")) {
  const s = String(el.className && el.className.baseVal ? el.className.baseVal : el.className || "");
  if (skip(s)) continue;
  const pm = s.match(/\b(white|black)\s+(pawn|knight|bishop|rook|queen|king)\b/);
  if (!pm) continue;
  const tr = el.style.transform || "";
  let col, row;
  const px = tr.match(/translate\(\s*(-?[\d.]+)px\s*,\s*(-?[\d.]+)px\s*\)/);
  const pct = tr.match(/translate\(\s*(-?[\d.]+)%\s*,\s*(-?[\d.]+)%\s*\)/);
  if (px) {
    col = Math.round(parseFloat(px[1]) / sq);
    row = Math.round(parseFloat(px[2]) / sq);
  } else if (pct) {
    col = Math.round(parseFloat(pct[1]) / 12.5);
    row = Math.round(parseFloat(pct[2]) / 12.5);
  } else continue;
  if (col < 0 || col > 7 || row < 0 || row > 7) continue;
  const file = flipped ? 7 - col : col;
  const rank = flipped ? row : 7 - row;
  const key = "abcdefgh"[file] + String(rank + 1);
  if (map[key]) return null;
  const letter = names[pm[2]];
  map[key] = pm[1] === "white" ? letter.toUpperCase() : letter;
}
if (Object.keys(map).length < 2) return null;
return {map: map, flipped: flipped};
"""


# ------------------------------------------------- автозагрузка движков

MAIA_ELOS = (1100, 1200, 1300, 1400, 1500, 1600, 1700, 1800, 1900)


def _http_get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "ChessAssistant/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _download(url: str, dest: str, label: str) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "ChessAssistant/1.0"})
    tmp = dest + ".part"
    last = 0.0
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if time.time() - last > 1.5:
                last = time.time()
                if total:
                    log(f"Скачиваю {label}: {done * 100 // total}%")
    os.replace(tmp, dest)


def _github_assets(repo: str) -> list[dict]:
    data = _json.loads(_http_get(f"https://api.github.com/repos/{repo}/releases/latest").decode("utf-8"))
    return data.get("assets", [])


def _pick_asset(assets: list[dict], prefs: list[tuple[str, ...]]) -> dict | None:
    """prefs — список кортежей подстрок; берём первый, у которого совпали все."""
    for need in prefs:
        for a in assets:
            name = a["name"].lower()
            if name.endswith(".zip") and all(n in name for n in need):
                return a
    return None


def _find_exe(root: str, pred) -> str | None:
    if not os.path.isdir(root):
        return None
    for dirpath, _, files in os.walk(root):
        for name in files:
            if name.lower().endswith(".exe") and pred(name.lower()):
                return os.path.join(dirpath, name)
    return None


def _find_local(pred) -> str | None:
    for d in ENGINE_SEARCH_DIRS:
        found = _find_exe(d, pred)
        if found:
            return found
    return None


def _is_stockfish(n: str) -> bool:
    return "stockfish" in n


def _is_lc0(n: str) -> bool:
    return n.startswith("lc0") or n == "lc0.exe"


def _install_zip(prefs: list[tuple[str, ...]], repo: str, subdir: str, label: str, pred) -> str | None:
    try:
        assets = _github_assets(repo)
        asset = _pick_asset(assets, prefs)
        if not asset:
            log(f"{label}: не нашёл подходящий архив в релизе.")
            return None
        target = os.path.join(ENGINES_DIR, subdir)
        zpath = os.path.join(ENGINES_DIR, asset["name"])
        log(f"Скачиваю {label} ({asset['name']}, {asset['size'] // 1048576} МБ)…")
        _download(asset["browser_download_url"], zpath, label)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(target)
        try:
            os.remove(zpath)
        except OSError:
            pass
        exe = _find_exe(target, pred)
        if exe:
            log(f"{label} установлен:", exe)
        return exe
    except Exception as exc:  # noqa: BLE001
        log(f"Не удалось скачать {label}: {exc}")
        log("Проверь интернет или положи движок вручную в", ENGINES_DIR)
        return None


def ensure_stockfish() -> str | None:
    found = _find_local(_is_stockfish)
    if found:
        return found
    return _install_zip(
        [("windows", "x86-64-avx2"), ("windows", "x86-64-sse41-popcnt"), ("windows", "x86-64")],
        "official-stockfish/Stockfish", "stockfish", "Stockfish", _is_stockfish)


def ensure_lc0() -> str | None:
    found = _find_local(_is_lc0)
    if found:
        return found
    return _install_zip(
        [("windows", "cpu-dnnl"), ("windows", "cpu-openblas"), ("windows", "dnnl"), ("windows", "openblas")],
        "LeelaChessZero/lc0", "lc0", "lc0 (движок Maia)", _is_lc0)


def maia_weights_for(elo: int) -> str | None:
    """Файл весов Maia под нужный Elo: ищет локально, иначе скачивает."""
    elo = min(MAIA_ELOS, key=lambda e: abs(e - int(elo)))
    fname = f"maia-{elo}.pb.gz"
    home = os.path.expanduser("~")
    dirs = list(ENGINE_SEARCH_DIRS) + [
        os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "Desktop"),
        os.path.join(home, "Downloads"),
    ]
    for d in dirs:
        cand = os.path.join(d, fname)
        if os.path.isfile(cand):
            return cand
    dest = os.path.join(ENGINES_DIR, fname)
    for url in (
        f"https://github.com/CSSLab/maia-chess/releases/download/v1.0/{fname}",
        f"https://github.com/CSSLab/maia-chess/raw/master/maia_weights/{fname}",
    ):
        try:
            log(f"Скачиваю веса Maia {elo}…")
            _download(url, dest, f"Maia {elo}")
            log("Веса Maia готовы:", dest)
            return dest
        except Exception as exc:  # noqa: BLE001
            log("Не вышло:", exc)
    return None


def resolve_stockfish(path: str) -> str:
    path = (path or "").strip().strip('"')
    if path and os.path.isfile(path):
        log("Stockfish:", path)
        return path
    if path and not path.lower().endswith(".exe"):
        with_exe = path + ".exe"
        if os.path.isfile(with_exe):
            log("Stockfish:", with_exe)
            return with_exe
    local = _find_local(_is_stockfish)
    if local and not (path and os.path.isdir(path)):
        log("Stockfish:", local)
        return local
    roots = []
    if path and os.path.isdir(path):
        roots.append(path)
    desktop = os.path.join(os.path.expanduser("~"), "Desktop", "stockfish")
    onedrive = os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop", "stockfish")
    for extra in (desktop, onedrive):
        if os.path.isdir(extra) and extra not in roots:
            roots.append(extra)
    found_exe = []
    for root in roots:
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                low = name.lower()
                if low.endswith(".exe") and "stockfish" in low:
                    found_exe.append(os.path.join(dirpath, name))
    if found_exe:
        found_exe.sort(key=len)
        log("Stockfish:", found_exe[0])
        return found_exe[0]
    found = shutil.which("stockfish") or shutil.which("stockfish.exe")
    if found:
        log("Stockfish:", found)
        return found
    auto = ensure_stockfish()
    if auto:
        log("Stockfish:", auto)
        return auto
    raise RuntimeError("Stockfish не найден и не скачался. Проверь интернет или укажи exe в «Дополнительно».")


WEIGHT_EXT = (".pb.gz", ".pb", ".onnx", ".gz")


def resolve_maia(path: str) -> str | None:
    """Возвращает путь к UCI-движку (lc0.exe / maia3-uci) или None.

    Если по ошибке указан файл весов (maia-1900.pb.gz) — он переносится в
    maia_weights, а lc0.exe ищется автоматически.
    """
    path = (path or "").strip().strip('"')
    if path.lower().endswith(WEIGHT_EXT):
        if os.path.isfile(path) and not str(CONFIG.get("maia_weights") or "").strip():
            CONFIG["maia_weights"] = path
        log("В поле Maia указан файл весов, а не программа — ищу lc0.exe сам.")
        path = ""
    if path:
        if os.path.isfile(path):
            log("Maia:", path)
            return path
        if not path.lower().endswith(".exe") and os.path.isfile(path + ".exe"):
            log("Maia:", path + ".exe")
            return path + ".exe"
        found = shutil.which(path)
        if found:
            log("Maia:", found)
            return found
        log("Maia не найдена по пути:", path)

    # автопоиск
    local = _find_local(_is_lc0)
    if local:
        return local
    for name in ("lc0", "lc0.exe", "maia3-5m", "maia3-uci", "maia3-23m", "maia3-79m"):
        found = shutil.which(name)
        if found:
            log("Maia (из PATH):", found)
            return found
    dirs: list[str] = []
    w = str(CONFIG.get("maia_weights") or "").strip().strip('"')
    if w:
        dirs += [os.path.dirname(w), os.path.dirname(os.path.dirname(w))]
    sf = str(CONFIG.get("stockfish") or "").strip().strip('"')
    if sf:
        base = sf if os.path.isdir(sf) else os.path.dirname(sf)
        dirs += [base, os.path.dirname(base)]
    home = os.path.expanduser("~")
    for root in (os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "Desktop"),
                 os.path.join(home, "Downloads")):
        dirs.append(root)
    seen = set()
    for d in dirs:
        if not d or d in seen or not os.path.isdir(d):
            continue
        seen.add(d)
        direct = os.path.join(d, "lc0.exe")
        if os.path.isfile(direct):
            log("Maia (lc0 найден):", direct)
            return direct
        try:
            for sub in os.listdir(d):
                cand = os.path.join(d, sub, "lc0.exe")
                if sub.lower().startswith("lc0") and os.path.isfile(cand):
                    log("Maia (lc0 найден):", cand)
                    return cand
        except OSError:
            pass
    auto = ensure_lc0()
    if auto:
        return auto
    log("lc0.exe не найден и не скачался. Положи lc0.exe в", ENGINES_DIR)
    return None


def configure_maia(engine: chess.engine.SimpleEngine) -> None:
    """Настраивает Maia: веса (lc0) или Elo (Maia3)."""
    options = engine.options
    weights = str(CONFIG.get("maia_weights") or "").strip().strip('"')
    if not (weights and os.path.isfile(weights)):
        weights = MAIA_W_AUTO[0]
    elo = int(CONFIG.get("maia_elo") or 1500)
    MAIA_APPLIED[0] = (str(CONFIG.get("maia_weights") or "").strip().strip('"'), elo)

    conf: dict = {}
    if weights and os.path.isfile(weights) and "WeightsFile" in options:
        conf["WeightsFile"] = weights
        if "Backend" in options:
            avail = list(getattr(options["Backend"], "var", None) or [])
            for be in ("cuda", "dnnl", "openblas", "blas", "eigen", "onnx-cpu"):
                if be in avail:
                    # cuda только если есть NVIDIA; иначе падает при go — берём CPU
                    if be == "cuda":
                        continue
                    conf["Backend"] = be
                    break
            log("Backend lc0:", conf.get("Backend", "по умолчанию"), "| доступны:", ", ".join(avail) or "?")
        if "NNCacheSize" in options:
            conf["NNCacheSize"] = 0
        log("Maia weights:", weights)
    if "Elo" in options:
        conf["Elo"] = elo
    if "SelfElo" in options:
        conf["SelfElo"] = elo
    if "OppoElo" in options:
        conf["OppoElo"] = elo
    if "UCI_Elo" in options:
        conf["UCI_Elo"] = elo
    if conf:
        try:
            engine.configure(conf)
            log(f"Maia настроена (Elo≈{elo})")
        except Exception as exc:
            log("Не удалось настроить Maia:", exc)


def find_browser() -> tuple[str, str]:
    custom = str(CONFIG.get("browser") or "").strip().strip('"')
    if custom:
        if not os.path.isfile(custom):
            raise RuntimeError(f"Браузер не найден по пути: {custom}")
        kind = "edge" if os.path.basename(custom).lower().startswith("msedge") else "chrome"
        return kind, custom

    chrome = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    edge = [
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in chrome:
        if os.path.isfile(path):
            return "chrome", path
    for path in edge:
        if os.path.isfile(path):
            return "edge", path
    raise RuntimeError(
        "Не найден ни Chrome, ни Edge. Поставь Google Chrome "
        "или укажи exe браузера в настройках."
    )


def create_driver():
    kind, binary = find_browser()
    log("Браузер:", binary)

    if kind == "edge":
        from selenium.webdriver.edge.options import Options as EdgeOptions
        from selenium.webdriver.edge.service import Service as EdgeService
        from webdriver_manager.microsoft import EdgeChromiumDriverManager

        options = EdgeOptions()
        options.binary_location = binary
        options.add_argument("--start-maximized")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        svc = EdgeService(EdgeChromiumDriverManager().install())
        svc.creation_flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
        driver = webdriver.Edge(service=svc, options=options)
    else:
        options = Options()
        options.binary_location = binary
        options.add_argument("--start-maximized")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        svc = Service(ChromeDriverManager().install())
        svc.creation_flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
        driver = webdriver.Chrome(service=svc, options=options)

    driver.execute_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    return driver


# ------------------------------------------------------------------- движок

def configure_engine(engine: chess.engine.SimpleEngine) -> None:
    options = engine.options

    extra = {}
    if "Threads" in options:
        extra["Threads"] = max(1, min(8, (os.cpu_count() or 2) - 1))
    if "Hash" in options:
        extra["Hash"] = 256
    if extra:
        try:
            engine.configure(extra)
        except Exception:
            pass

    if CONFIG.get("full_strength", True):
        opts = {}
        if "UCI_LimitStrength" in options:
            opts["UCI_LimitStrength"] = False
        if "Skill Level" in options:
            opts["Skill Level"] = 20
        if opts:
            engine.configure(opts)
        log("Движок: полная сила")
        return
    if "UCI_LimitStrength" in options and "UCI_Elo" in options:
        elo_opt = options["UCI_Elo"]
        elo = max(int(elo_opt.min), min(int(elo_opt.max), int(CONFIG["elo"])))
        engine.configure({
            "UCI_LimitStrength": True,
            "UCI_Elo": elo,
            "Skill Level": 20,
        })
        log(f"Движок: UCI_Elo {elo} (допустимо {elo_opt.min}..{elo_opt.max})")
        return
    if "Skill Level" in options:
        level = max(0, min(20, int(CONFIG["skill_level"])))
        engine.configure({"Skill Level": level})
        log(f"Движок: Skill Level {level}")
        return
    log("Движок без ограничения силы")


def pieces_of(board: chess.Board) -> dict[str, str]:
    return {chess.square_name(sq): piece.symbol() for sq, piece in board.piece_map().items()}


def material(board: chess.Board, color: chess.Color) -> int:
    total = 0
    for pt, val in PIECE_VAL.items():
        total += val * (len(board.pieces(pt, color)) - len(board.pieces(pt, not color)))
    return total


def sacrifice_size(board: chess.Board, pv: list[chess.Move]) -> int:
    """Сколько материала мы отдаём по основной линии (после нашего последнего хода в PV)."""
    n = len(pv)
    if n % 2 == 0:
        n -= 1
    if n < 3:
        return 0
    us = board.turn
    base = material(board, us)
    b = board.copy()
    for mv in pv[:n]:
        b.push(mv)
    return max(0, base - material(b, us))


def eval_text(cand: dict) -> str:
    if cand["mate"] is not None:
        return f"мат в {abs(cand['mate'])}" if cand["mate"] > 0 else f"нам мат в {abs(cand['mate'])}"
    return f"{cand['cp'] / 100:+.2f}"


def _analyse_cands(board: chess.Board, engine: chess.engine.SimpleEngine,
                   think: float, multipv: int) -> list[dict]:
    """Общий разбор multipv → список кандидатов {move, mate, cp, pv}."""
    try:
        result = engine.analyse(board, chess.engine.Limit(time=think), multipv=multipv)
    except chess.engine.EngineError as exc:
        log("Ошибка движка:", exc)
        return []
    if isinstance(result, dict):
        result = [result]
    cands: list[dict] = []
    for info in result:
        pv = list(info.get("pv") or [])
        score = info.get("score")
        if not pv or score is None:
            continue
        mv = pv[0]
        if mv not in board.legal_moves:
            continue
        rel = score.relative
        mate = rel.mate()
        cp = rel.score(mate_score=100000)
        cands.append({"move": mv, "mate": mate, "cp": 0 if cp is None else int(cp), "pv": pv})
    cands.sort(key=lambda c: c["cp"], reverse=True)
    return cands


def _score_of_move(board: chess.Board, engine: chess.engine.SimpleEngine,
                   move: chess.Move, think: float) -> dict | None:
    """Оценка конкретного хода Stockfish'ем (root_moves)."""
    try:
        info = engine.analyse(board, chess.engine.Limit(time=think), root_moves=[move])
    except Exception:  # noqa: BLE001
        return None
    score = info.get("score")
    if score is None:
        return None
    rel = score.relative
    mate = rel.mate()
    cp = rel.score(mate_score=100000)
    return {"move": move, "mate": mate, "cp": 0 if cp is None else int(cp),
            "pv": list(info.get("pv") or [move])}


def material_gain(board: chess.Board, pv: list[chess.Move]) -> int:
    """Сколько материала мы выигрываем по линии PV (с учётом ответа соперника)."""
    n = len(pv) - (len(pv) % 2)
    if n < 2:
        n = len(pv)
    us = board.turn
    base = material(board, us)
    b = board.copy()
    for mv in pv[:n]:
        b.push(mv)
    return material(b, us) - base


def choose_move_maia(board: chess.Board, maia: chess.engine.SimpleEngine,
                     stockfish: chess.engine.SimpleEngine | None):
    """Гибридная Maia: почти всегда играет Maia, Stockfish включается редко.

    Stockfish быстро оценивает позицию, но ход делает только если:
      • есть мат (наш в N ходов или грозящий нам);
      • можно выиграть много материала (ферзь, ладья — порог maia_win_material).
    Во всех остальных случаях ходит Maia; Stockfish лишь отсеивает её явные зевки.
    """
    if board.is_game_over():
        return None

    win_mat = int(CONFIG.get("maia_win_material", 5))
    tol = int(CONFIG.get("maia_tolerance", 70))
    quick_t = max(0.12, float(CONFIG.get("mate_check_time", 0.2)))
    if CONFIG.get("fast_poll"):      # быстрые режимы: короткая проверка
        quick_t = 0.08
    sf_mpv = max(1, int(CONFIG.get("maia_sf_mpv", 4)))

    cands: list[dict] = []
    if stockfish is not None:
        cands = _analyse_cands(board, stockfish, quick_t, sf_mpv)
    sf_best = cands[0] if cands else None

    why = ""
    if sf_best is not None:
        mate = sf_best["mate"]
        if mate is not None:
            why = f"мат в {abs(mate)}" if mate > 0 else f"грозит мат в {abs(mate)}"
        else:
            # сильный выигрыш материала: хороший по оценке ход, после которого мы в плюсе по фигурам
            for c in cands:
                if c["cp"] >= sf_best["cp"] - 50 and material_gain(board, c["pv"]) >= win_mat:
                    why = f"выигрыш материала +{material_gain(board, c['pv'])}"
                    break

    # --- критическая позиция: полноценный Stockfish
    if why and stockfish is not None and sf_best is not None:
        think = max(0.3, float(CONFIG["analyse_time"]))
        full = _analyse_cands(board, stockfish, think, max(1, int(CONFIG.get("multipv", 1)))) or [sf_best]
        mates = [c for c in full if c["mate"] is not None and c["mate"] > 0]
        if mates:
            mates.sort(key=lambda c: (c["mate"], -sacrifice_size(board, c["pv"])))
            c = mates[0]
            return c["move"], eval_text(c), f"Мат в {c['mate']} [SF]", False
        best = full[0]
        return best["move"], eval_text(best), f"Stockfish ({why})", False

    # --- обычная позиция: Maia + проверка на зевок
    try:
        result = maia.play(board, chess.engine.Limit(nodes=max(1, int(CONFIG.get("maia_nodes", 1)))))
        move = result.move
        if move is None or move not in board.legal_moves:
            raise RuntimeError("Maia вернула недопустимый ход")
    except Exception as exc:  # noqa: BLE001
        log("Maia ошибка, fallback на Stockfish:", exc)
        if sf_best is None:
            return None
        return sf_best["move"], eval_text(sf_best), "SF (fallback)", False

    if sf_best is None or stockfish is None:
        return move, "Maia", "Maia", False

    mc = next((c for c in cands if c["move"] == move), None)
    if mc is None:
        mc = _score_of_move(board, stockfish, move, quick_t)
    if mc is None:
        return move, eval_text(sf_best), "Maia", False

    # потеря в «винрейте», а не в пешках — так мягче в уже решённых позициях
    loss_cp = sf_best["cp"] - mc["cp"]
    loses_mate = sf_best["mate"] is not None and sf_best["mate"] > 0 and not (mc["mate"] and mc["mate"] > 0)
    bad = loss_cp > tol or loses_mate or (mc["mate"] is not None and mc["mate"] < 0)
    if bad:
        # из хороших ходов Stockfish берём тот, что ближе всего к «человеческому» выбору:
        # лучший по оценке (список уже отсортирован)
        log(f"Maia: {board.san(move)} теряет {loss_cp / 100:.2f} → беру {board.san(sf_best['move'])}")
        return sf_best["move"], eval_text(sf_best), "Maia→SF (отсев зевка)", False
    return move, eval_text(mc), "Maia ✓", False


def premove_view(board: chess.Board, moves: list[chess.Move]) -> dict[str, str]:
    """Как может выглядеть доска, если сайт рисует премувы как уже сделанные ходы."""
    m = pieces_of(board)
    for mv in moves:
        pc = m.pop(chess.square_name(mv.from_square), None)
        if pc:
            m[chess.square_name(mv.to_square)] = pc
    return m


def premove_status(board: chess.Board, info: dict) -> str:
    """'on' — партия идёт по предсказанной линии, 'done' — линия сыграна целиком, 'off' — соперник отклонился."""
    n = info["n"]
    line = info["line"]
    played = board.move_stack[n:]
    if len(board.move_stack) < n or len(played) > len(line) or played != line[:len(played)]:
        return "off"
    return "done" if len(played) == len(line) else "on"


def _premove_step(board: chess.Board, engine: chess.engine.SimpleEngine, our_color: chess.Color,
                  low: bool = False):
    """Один шаг премува: на доске ходит соперник. Возвращает (наш ход, ход соперника, SAN) или None.

    В «безопасном» режиме ответ должен оставаться хорошим и против запасных
    ходов соперника (сайт сам выполнит премув, если он легален).
    Для стилей кроме «Лучший ход» (в т.ч. Maia) премувятся только ответные взятия.
    """
    if board.is_game_over() or board.turn == our_color:
        return None
    t = max(0.05, float(CONFIG.get("premove_time", 0.15)))
    safe = bool(CONFIG.get("premove_safe", True))
    alts_n = max(1, int(CONFIG.get("premove_alts", 3)))
    margin = int(CONFIG.get("premove_margin", 150))
    tol = int(CONFIG.get("premove_tol", 60))
    strict = str(CONFIG.get("style", "best")) != "best"
    if low:  # цейтнот: максимально быстро, без проверок и без ограничений стиля
        t = 0.05
        safe = False
        strict = False

    opp = _analyse_cands(board, engine, t, alts_n if safe else 1)
    if not opp:
        return None
    main = opp[0]
    if main["mate"] is not None:
        return None  # позиция решается матом — без премувов
    opp_mv = main["move"]
    alts = [c for c in opp if c["cp"] >= main["cp"] - margin][:alts_n] if safe else [main]

    b1 = board.copy()
    b1.push(opp_mv)
    if b1.is_game_over():
        return None

    reply = book_move(b1, our_color)
    if reply is None:
        res = _analyse_cands(b1, engine, t, 1)
        if not res:
            return None
        if res[0]["mate"] is not None and res[0]["mate"] < 0:
            return None
        reply = res[0]["move"]
        if strict and not (b1.is_capture(reply) and reply.to_square == opp_mv.to_square):
            return None
    if reply not in b1.legal_moves or reply.promotion:
        return None
    if b1.is_castling(reply) or b1.is_en_passant(reply):
        return None

    for c in alts:
        if c["move"] == opp_mv:
            continue
        b2 = board.copy()
        b2.push(c["move"])
        if b2.is_game_over() or reply not in b2.legal_moves:
            return None
        best2 = _analyse_cands(b2, engine, t, 1)
        sc = _score_of_move(b2, engine, reply, t)
        if not best2 or sc is None or best2[0]["cp"] - sc["cp"] > tol:
            return None
    return reply, opp_mv, b1.san(reply)


def choose_premove(board: chess.Board, engine: chess.engine.SimpleEngine, our_color: chess.Color,
                   low: bool = False):
    """Цепочка премувов (глубина 1–3) по предсказанной линии: список (наш ход, ход соперника, SAN).

    Цепочки из нескольких премувов — только на chess.com; на lichess премув один.
    """
    depth = max(1, min(3, int(CONFIG.get("premove_depth", 2))))
    if CONFIG.get("site") != "chess.com":
        depth = 1
    steps = []
    cur = board.copy()
    for _ in range(depth):
        st = _premove_step(cur, engine, our_color, low)
        if st is None:
            break
        steps.append(st)
        cur.push(st[1])
        cur.push(st[0])
        if cur.is_game_over():
            break
    return steps or None


def quick_move(board: chess.Board, engine: chess.engine.SimpleEngine):
    """Мгновенный ход для цейтнота, если премув не сыграл."""
    cands = _analyse_cands(board, engine, 0.05, 1)
    if cands:
        c = cands[0]
        return c["move"], eval_text(c), "Цейтнот", False
    legal = list(board.legal_moves)
    if not legal:
        return None
    return legal[0], "—", "Цейтнот", False


def choose_move(board: chess.Board, engine: chess.engine.SimpleEngine,
                maia_engine: chess.engine.SimpleEngine | None = None):
    """Возвращает (ход, текст оценки, заметка, brilliant) или None.

    Если style==maia и maia_engine задан — гибрид Maia/Stockfish.
    Иначе — обычная логика на engine (Stockfish).
    """
    if board.is_game_over():
        return None

    style = str(CONFIG.get("style", "best"))
    if style == "maia" and maia_engine is not None:
        return choose_move_maia(board, maia_engine, engine)

    think = max(0.05, float(CONFIG["analyse_time"]))
    mpv = 1 if style == "best" else max(1, int(CONFIG["multipv"]))
    cands = _analyse_cands(board, engine, think, mpv)
    if not cands:
        return None
    best = cands[0]

    def brill(c: dict) -> bool:
        if sacrifice_size(board, c["pv"]) < 2:
            return False
        if c["mate"] is not None and c["mate"] > 0:
            return True
        return best["cp"] < 900 and c["cp"] >= -50 and c["cp"] >= best["cp"] - 60

    # Мат всегда приоритетен (кратчайший; при равенстве — с большей жертвой)
    mates = [c for c in cands if c["mate"] is not None and c["mate"] > 0]
    if mates:
        mates.sort(key=lambda c: (c["mate"], -sacrifice_size(board, c["pv"])))
        c = mates[0]
        return c["move"], eval_text(c), f"Мат в {c['mate']}", False

    tol = int(CONFIG.get("tolerance", 80))

    if style == "sacrifice" and best["cp"] < 900:
        pool = []
        for c in cands:
            if c["cp"] < best["cp"] - tol or c["cp"] < -50:
                continue
            size = sacrifice_size(board, c["pv"])
            if size >= 2:
                pool.append((size, c["cp"], c))
        if pool:
            pool.sort(key=lambda t: (t[0], t[1]), reverse=True)
            size, _, c = pool[0]
            return c["move"], eval_text(c), f"Жертва (−{size} материала)", True
        return best["move"], eval_text(best), "Жертв нет — лучший ход", brill(best)

    if style == "aggressive":
        scored = []
        for c in cands:
            if c["cp"] < best["cp"] - tol:
                continue
            mv = c["move"]
            bonus = 0
            if board.gives_check(mv):
                bonus += 25
            if board.is_capture(mv):
                bonus += 15
            scored.append((c["cp"] + bonus, c))
        scored.sort(key=lambda t: t[0], reverse=True)
        c = scored[0][1]
        return c["move"], eval_text(c), "Атака", brill(c)

    if style == "human" and best["cp"] < 120:
        scores = [c["cp"] for c in cands]
        if random.random() < float(CONFIG["blunder_chance"]) and len(cands) > 2:
            c = random.choice(cands[1:min(4, len(cands))])
            return c["move"], eval_text(c), "Неточность", False
        rnd = min(1.0, max(0.0, float(CONFIG["human_randomness"])))
        weights = [max(1, s + 400) ** (1.0 - rnd) for s in scores]
        c = random.choices(cands, weights=weights, k=1)[0]
        return c["move"], eval_text(c), "", False

    return best["move"], eval_text(best), "", brill(best)


# ------------------------------------------------------------- звук бриллианта

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# звуки хранятся в служебной папке (не рядом со скриптом / не на рабочем столе)
SOUND_DIR = os.path.join(DATA_DIR, "sounds")
BRILLIANT_URL = "https://www.myinstants.com/media/sounds/witty-alien-brilliant-scream.mp3"
BRILLIANT_MP3 = os.path.join(SOUND_DIR, "witty-alien-brilliant-scream.mp3")
DEFAULT_SOUND = os.path.join(SOUND_DIR, "brilliant_default.wav")  # запасной, если mp3 не скачался
REPORT_DIR = os.path.join(SCRIPT_DIR, "reports")


def _write_tones(path: str, notes: list, decay: float = 5.0) -> None:
    """notes: [([частоты], длительность), ...] — аккорды и мелодия в wav."""
    rate = 44100
    frames = bytearray()
    for freqs, dur in notes:
        n = int(rate * dur)
        for i in range(n):
            t = i / rate
            env = min(1.0, i / 200.0) * math.exp(-decay * i / n)
            smp = sum(math.sin(2 * math.pi * f * t) + 0.35 * math.sin(2 * math.pi * f * 2 * t)
                      + 0.12 * math.sin(2 * math.pi * f * 3 * t) for f in freqs) / math.sqrt(len(freqs))
            val = int(max(-1.0, min(1.0, env * smp * 0.55)) * 32767)
            frames += val.to_bytes(2, "little", signed=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def make_default_sound(path: str) -> None:
    _write_tones(path, [([659.25], 0.10), ([830.61], 0.10), ([987.77], 0.10), ([1318.51], 0.55)])


DEFAULT_MATE_SOUND = os.path.join(SOUND_DIR, "mate_default.wav")


def make_mate_sound(path: str) -> None:
    """Низкий нарастающий «удар» с мажорным аккордом — отличается от звонкого бриллианта."""
    _write_tones(path, [([196.0], 0.13), ([261.63], 0.13), ([329.63], 0.13),
                        ([261.63, 329.63, 392.0, 523.25], 1.0)], decay=3.5)


SOUND_DEFAULTS = {
    "brilliant": (DEFAULT_SOUND, make_default_sound),
    "mate": (DEFAULT_MATE_SOUND, make_mate_sound),
}


def _mci(cmd: str) -> None:
    ctypes.windll.winmm.mciSendStringW(cmd, None, 0, None)


def play_sound(path: str = "", kind: str = "brilliant") -> None:
    """Играет твой файл (wav/mp3), а если не задан — встроенный звук (kind: brilliant | mate)."""
    try:
        path = (path or "").strip().strip('"')
        if not path or not os.path.isfile(path):
            os.makedirs(SOUND_DIR, exist_ok=True)
            path = ""
            if kind == "brilliant":  # звук с myinstants, качается один раз
                if not os.path.isfile(BRILLIANT_MP3):
                    try:
                        _download(BRILLIANT_URL, BRILLIANT_MP3, "звук бриллианта")
                    except Exception as exc:  # noqa: BLE001
                        log("Звук бриллианта не скачался, играю запасной:", exc)
                if os.path.isfile(BRILLIANT_MP3):
                    path = BRILLIANT_MP3
            if not path:
                path, maker = SOUND_DEFAULTS.get(kind, SOUND_DEFAULTS["brilliant"])
                if not os.path.isfile(path):
                    maker(path)
        if sys.platform == "win32":
            if path.lower().endswith(".wav"):
                import winsound
                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                alias = "ca_" + kind
                _mci(f"close {alias}")
                _mci(f'open "{path}" type mpegvideo alias {alias}')
                _mci(f"play {alias}")
        else:
            log("Звук:", path)
    except Exception as exc:  # noqa: BLE001
        log("Не удалось проиграть звук:", exc)


# ------------------------------------------------------------ отчёт о партии

LABELS = {
    "brilliant": "Гениальный !!",
    "best": "Лучший",
    "excellent": "Отличный",
    "good": "Хороший",
    "inaccuracy": "Неточность ?!",
    "mistake": "Ошибка ?",
    "blunder": "Зевок ??",
}
LABEL_ORDER = list(LABELS)
REPORT_COLORS = {
    "brilliant": "#0a9396",
    "best": "#2d8a34",
    "excellent": "#4c9a2a",
    "good": "#666666",
    "inaccuracy": "#b8860b",
    "mistake": "#d2691e",
    "blunder": "#c62828",
}


def win_pct(cp: float) -> float:
    cp = max(-1000.0, min(1000.0, float(cp)))
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def move_accuracy(loss: float) -> float:
    return max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * loss) - 3.1669))


def _pos_cp(info, board: chess.Board) -> int:
    """Оценка позиции с точки зрения того, чей ход."""
    if info is None:
        return -10000 if board.is_checkmate() else 0
    return int(info["score"].relative.score(mate_score=10000))


def _cp_text(cp_white: int) -> str:
    return "мат" if abs(cp_white) >= 9000 else f"{cp_white / 100:+.2f}"


def analyze_game(engine, board: chess.Board, our_color: chess.Color) -> dict | None:
    moves = list(board.move_stack)
    base = board.root()
    per_move = max(0.05, float(CONFIG.get("report_time", 0.4)))

    boards = [base.copy()]
    for mv in moves:
        nb = boards[-1].copy()
        nb.push(mv)
        boards.append(nb)

    infos = []
    total = len(boards)
    for i, b in enumerate(boards):
        if QUIT.is_set():
            return None
        if b.is_game_over():
            infos.append(None)
        else:
            infos.append(engine.analyse(b, chess.engine.Limit(time=per_move)))
        if total >= 8 and (i + 1) in {total // 4, total // 2, (3 * total) // 4}:
            log(f"Анализ партии: {i + 1}/{total}")

    rows = []
    evals = [_pos_cp(infos[0], boards[0])]
    counts = {"w": dict.fromkeys(LABEL_ORDER, 0), "b": dict.fromkeys(LABEL_ORDER, 0)}
    accs: dict[str, list[float]] = {"w": [], "b": []}

    for i, mv in enumerate(moves):
        b0, b1 = boards[i], boards[i + 1]
        mover = b0.turn
        cp0 = _pos_cp(infos[i], b0)
        cp1 = -_pos_cp(infos[i + 1], b1)
        loss = max(0.0, win_pct(cp0) - win_pct(cp1))
        best_mv = None
        if infos[i] is not None:
            pv0 = infos[i].get("pv") or []
            best_mv = pv0[0] if pv0 else None

        sac = 0
        if infos[i + 1] is not None:
            pv = list(infos[i + 1].get("pv") or [])
            n = len(pv) - (len(pv) % 2)
            if n >= 2:
                tmp = b1.copy()
                for m in pv[:n]:
                    tmp.push(m)
                sac = max(0, material(b0, mover) - material(tmp, mover))

        if sac >= 2 and loss < 2.5 and cp1 >= -50 and win_pct(cp0) < 92:
            key = "brilliant"
        elif mv == best_mv or loss < 0.3:
            key = "best"
        elif loss < 2:
            key = "excellent"
        elif loss < 5:
            key = "good"
        elif loss < 10:
            key = "inaccuracy"
        elif loss < 20:
            key = "mistake"
        else:
            key = "blunder"

        side = "w" if mover == chess.WHITE else "b"
        counts[side][key] += 1
        accs[side].append(move_accuracy(loss))
        cpw = cp1 if mover == chess.WHITE else -cp1
        evals.append(cpw)
        rows.append({
            "n": i // 2 + 1,
            "side": side,
            "san": b0.san(mv),
            "key": key,
            "label": LABELS[key],
            "eval": _cp_text(cpw),
            "best": b0.san(best_mv) if best_mv and best_mv != mv else "",
            "loss": round(loss, 1),
        })

    # PGN с комментариями
    pgn_path = ""
    try:
        os.makedirs(REPORT_DIR, exist_ok=True)
        game = chess.pgn.Game()
        if base.fen() != chess.STARTING_FEN:
            game.setup(base)
        game.headers["Event"] = "Chess Assistant"
        game.headers["Site"] = str(CONFIG.get("site", ""))
        game.headers["Date"] = datetime.date.today().strftime("%Y.%m.%d")
        game.headers["White"] = "Я" if our_color == chess.WHITE else "Соперник"
        game.headers["Black"] = "Я" if our_color == chess.BLACK else "Соперник"
        game.headers["Result"] = board.result(claim_draw=False) if board.is_game_over() else "*"
        node = game
        for row, mv in zip(rows, moves):
            node = node.add_variation(mv)
            node.comment = f"{row['label']} {row['eval']}"
        pgn_path = os.path.join(REPORT_DIR, time.strftime("game_%Y%m%d_%H%M%S.pgn"))
        with open(pgn_path, "w", encoding="utf-8") as f:
            f.write(str(game) + "\n\n")
    except Exception as exc:  # noqa: BLE001
        log("PGN не сохранён:", exc)
        pgn_path = ""

    return {
        "rows": rows,
        "evals": evals,
        "counts": counts,
        "acc": {k: (round(sum(v) / len(v), 1) if v else None) for k, v in accs.items()},
        "result": board.result() if board.is_game_over() else "партия не завершена на доске",
        "ours": "w" if our_color == chess.WHITE else "b",
        "pgn": pgn_path,
    }


def _report_worker(board: chess.Board, our_color: chess.Color) -> None:
    eng = None
    try:
        eng = popen_engine(ENGINE_PATH[0])
        opts = eng.options
        conf = {}
        if "Threads" in opts:
            conf["Threads"] = max(1, (os.cpu_count() or 2) // 2)
        if "Hash" in opts:
            conf["Hash"] = 128
        if "UCI_LimitStrength" in opts:
            conf["UCI_LimitStrength"] = False
        if "Skill Level" in opts:
            conf["Skill Level"] = 20
        if conf:
            eng.configure(conf)
        data = analyze_game(eng, board, our_color)
        if data:
            UI.put(("report", data))
            log("Отчёт готов.", f"Точность: белые {data['acc']['w']}%, чёрные {data['acc']['b']}%.")
    except Exception as exc:  # noqa: BLE001
        log("Не удалось сделать отчёт:", exc)
    finally:
        if eng is not None:
            try:
                eng.quit()
            except Exception:
                pass


def make_report(board: chess.Board, our_color: chess.Color) -> None:
    """Запускает анализ партии в отдельном потоке (со своим Stockfish)."""
    if len(board.move_stack) < 2:
        log("Слишком мало ходов для отчёта.")
        return
    log(f"Анализирую партию для отчёта ({len(board.move_stack)} ходов)…")
    threading.Thread(target=_report_worker, args=(board.copy(), our_color), daemon=True).start()


def diagnose(driver) -> str:
    try:
        info = driver.execute_script(
            "const b=document.querySelector('wc-chess-board, chess-board, #board-layout-chessboard .board');"
            "const r=b&&b.getBoundingClientRect();"
            "const sample=[...document.querySelectorAll('.piece')].slice(0,3)"
            ".map(p=>String(p.className||'').slice(0,90));"
            "return {url: location.href,"
            " boards: document.querySelectorAll('wc-chess-board, chess-board, cg-board').length,"
            " pieces: document.querySelectorAll('.piece, piece').length,"
            " inside: b ? b.querySelectorAll('.piece').length : 0,"
            " bw: r ? Math.round(r.width) : 0,"
            " shadow: !!(document.querySelector('wc-chess-board, chess-board')||{}).shadowRoot,"
            " sample: sample,"
            " iframes: document.querySelectorAll('iframe').length};"
        )
        return str(info)
    except Exception as exc:  # noqa: BLE001
        return f"JS не выполняется: {exc}"


# ---------------------------------------------------------- дебютная книга

_BOOK_CACHE: dict[str, list[list[chess.Move]]] = {}


def parsed_lines(name: str) -> list[list[chess.Move]]:
    if name in _BOOK_CACHE:
        return _BOOK_CACHE[name]
    out: list[list[chess.Move]] = []
    for text in OPENINGS[name]["lines"]:
        b = chess.Board()
        moves: list[chess.Move] = []
        for san in text.split():
            try:
                moves.append(b.push_san(san))
            except Exception:
                log(f"Дебют «{name}»: не понял ход {san} в линии «{text}», линия обрезана.")
                break
        if moves:
            out.append(moves)
    _BOOK_CACHE[name] = out
    return out


_ADAPT_LAST: list = [None]


def _book_options(name: str, stack: list, board: chess.Board) -> list[chess.Move]:
    n = len(stack)
    options: list[chess.Move] = []
    for line in parsed_lines(name):
        if len(line) > n and line[:n] == stack:
            mv = line[n]
            if mv in board.legal_moves and mv not in options:
                options.append(mv)
    return options


def book_move(board: chess.Board, our_color: chess.Color) -> chess.Move | None:
    name = str(CONFIG.get("opening") or "")
    op = OPENINGS.get(name)
    side = "w" if our_color == chess.WHITE else "b"
    if not op or op["color"] != side:
        return None
    if board.root().fen() != chess.STARTING_FEN:  # партия не с начальной позиции — книга неприменима
        return None
    stack = board.move_stack
    if not stack:
        _ADAPT_LAST[0] = None
    options = _book_options(name, stack, board)
    if options:
        return random.choice(options)
    # «Адаптация книги»: соперник свернул — ищем другой дебют того же типа и цвета под эту позицию
    if CONFIG.get("book_adapt", False) and stack:
        alts = [(alt, _book_options(alt, stack, board)) for alt, aop in OPENINGS.items()
                if alt != name and aop["color"] == side and aop["kind"] == op["kind"]]
        alts = [(alt, opts) for alt, opts in alts if opts]
        if alts:
            alt, opts = random.choice(alts)
            if _ADAPT_LAST[0] != alt:
                _ADAPT_LAST[0] = alt
                log(f"Книга: соперник свернул — перехожу на «{alt}».")
            return random.choice(opts)
    return None


def human_delay(board: chess.Board, move: chess.Move, lo: float, hi: float, book: bool) -> float:
    """Пауза перед ходом зависит от позиции: единственный ход и размен — быстро, сложная позиция — дольше."""
    if book:
        return random.uniform(0.3, 1.1)
    legal = board.legal_moves.count()
    if legal == 1:
        return random.uniform(0.15, 0.4)
    if board.move_stack and board.is_capture(move) and move.to_square == board.peek().to_square:
        return random.uniform(0.4, 1.0)
    delay = random.uniform(lo, hi) * min(1.8, max(0.5, legal / 30))
    if random.random() < 0.08:
        delay *= 1.8
    return delay


# ------------------------------------------------------- работа с браузером

def read_once(driver):
    site = "chess.com" if CONFIG["site"] == "chess.com" else "lichess"
    try:
        data = driver.execute_script(READ_JS, site)
    except Exception:
        return None
    if not data or not data.get("map"):
        return None
    return {"map": dict(data["map"]), "flipped": bool(data["flipped"])}


META_JS = r"""
const kind = arguments[0];
function ms(t) {
  t = String(t || "").replace(/\s+/g, "");
  const m = t.match(/(?:(\d+):)?(\d+):(\d+)(?:[.,](\d))?/);
  if (!m) return null;
  return (((m[1] ? +m[1] : 0) * 60 + +m[2]) * 60 + +m[3]) * 1000 + (m[4] ? +m[4] * 100 : 0);
}
function largest(nodes) {
  let best = null, area = 0;
  for (const n of nodes) {
    const r = n.getBoundingClientRect();
    const a = r.width * r.height;
    if (a > area && r.width > 80) { area = a; best = n; }
  }
  return best;
}
const com = kind === "chess.com";
const bottom = document.querySelector(com ? ".clock-bottom" : ".rclock-bottom");
const top = document.querySelector(com ? ".clock-top" : ".rclock-top");
function info(el) {
  if (!el) return {ms: null, active: null};
  const tn = el.querySelector(".clock-time-monospace, .time") || el;
  const cls = String(el.className || "");
  const active = com ? /clock-player-turn/.test(cls) : /\brunning\b/.test(cls);
  return {ms: ms(tn.textContent), active: active};
}
const b = info(bottom), t = info(top);
const last = [];
try {
  if (com) {
    const nodes = [
      ...document.querySelectorAll("wc-chess-board, chess-board"),
      ...document.querySelectorAll("#board-layout-chessboard"),
    ];
    const board = largest(nodes) || nodes[0];
    if (board) {
      const roots = [];
      if (board.shadowRoot) roots.push(board.shadowRoot);
      roots.push(board);
      const host = document.querySelector("wc-chess-board, chess-board");
      if (host && host !== board) {
        if (host.shadowRoot) roots.push(host.shadowRoot);
        roots.push(host);
      }
      const seen = new Set();
      for (const root of roots) {
        for (const el of root.querySelectorAll(".highlight")) {
          if (seen.has(el)) continue;
          seen.add(el);
          const cls = String(typeof el.className === "string" ? el.className : (el.getAttribute("class") || ""));
          const sm = cls.match(/\bsquare-(\d)(\d)\b/);
          if (sm) last.push("abcdefgh"[parseInt(sm[1], 10) - 1] + sm[2]);
        }
      }
    }
  } else {
    const board = largest(document.querySelectorAll("cg-board"));
    if (board) {
      const wrap = board.closest(".cg-wrap") || board.parentElement;
      const flipped = !!(wrap && /\borientation-black\b/.test(wrap.className));
      const sq = board.getBoundingClientRect().width / 8;
      for (const el of board.querySelectorAll("square.last-move")) {
        const tr = el.style.transform || "";
        const px = tr.match(/translate\(\s*(-?[\d.]+)px\s*,\s*(-?[\d.]+)px\s*\)/);
        if (!px || !sq) continue;
        const col = Math.round(parseFloat(px[1]) / sq), row = Math.round(parseFloat(px[2]) / sq);
        if (col < 0 || col > 7 || row < 0 || row > 7) continue;
        const file = flipped ? 7 - col : col, rank = flipped ? row : 7 - row;
        last.push("abcdefgh"[file] + String(rank + 1));
      }
    }
  }
} catch (e) {}
return {my_ms: b.ms, opp_ms: t.ms, bottom_active: b.active, top_active: t.active, last: last};
"""


def read_meta(driver) -> dict | None:
    """Часы и подсветка последнего хода (для цейтнота и определения очереди хода)."""
    site = "chess.com" if CONFIG["site"] == "chess.com" else "lichess"
    try:
        data = driver.execute_script(META_JS, site)
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None


def is_low_time(driver) -> bool:
    """True, если на нашем (нижнем) циферблате меньше порога секунд."""
    if not CONFIG.get("lowtime_premove", True):
        return False
    meta = read_meta(driver)
    ms = meta.get("my_ms") if meta else None
    return ms is not None and ms < float(CONFIG.get("lowtime_sec", 1.5)) * 1000


def infer_turn(meta: dict | None, observed: dict[str, str], ours: chess.Color) -> chess.Color | None:
    """Чей ход: по бегущему часу, иначе по цвету фигуры на клетке последнего хода."""
    if not meta:
        return None
    ba, ta = meta.get("bottom_active"), meta.get("top_active")
    if ba is True and not ta:
        return ours
    if ta is True and not ba:
        return not ours
    colors = set()
    for sq in meta.get("last") or []:
        sym = observed.get(sq)
        if sym:
            colors.add(chess.WHITE if sym.isupper() else chess.BLACK)
    if len(colors) == 1:
        return not colors.pop()
    return None


def _castle_rights(m: dict[str, str]) -> int:
    """Рокировка возможна, если король и ладья стоят на своих местах (истории ходов нет)."""
    r = 0
    if m.get("e1") == "K":
        if m.get("h1") == "R":
            r |= chess.BB_H1
        if m.get("a1") == "R":
            r |= chess.BB_A1
    if m.get("e8") == "k":
        if m.get("h8") == "r":
            r |= chess.BB_H8
        if m.get("a8") == "r":
            r |= chess.BB_A8
    return r


def board_from_observed(observed: dict[str, str], turn: chess.Color) -> chess.Board:
    b = chess.Board(None)
    for name, sym in observed.items():
        b.set_piece_at(chess.parse_square(name), chess.Piece.from_symbol(sym))
    b.turn = turn
    b.castling_rights = _castle_rights(observed)
    return b


def setup_board(board: chess.Board, driver, observed: dict[str, str], flipped: bool) -> bool:
    """Строит позицию по тому, что на экране (партия с любой позиции / повторная синхронизация)."""
    ours = chess.BLACK if flipped else chess.WHITE
    guess = infer_turn(read_meta(driver), observed, ours)
    first = guess if guess is not None else ours
    for turn in (first, not first):
        nb = board_from_observed(observed, turn)
        if nb.is_valid():
            board.set_fen(nb.fen())
            how = "по часам/последнему ходу" if (guess is not None and turn == guess) else "предположительно"
            log(f"Позиция взята с доски. Ход {'белых' if turn == chess.WHITE else 'чёрных'} ({how}).")
            return True
    log("Не удалось разобрать позицию на доске (нет королей или позиция невозможна).")
    return False


def read_settled(driver, delay: float = 0.12):
    first = read_once(driver)
    if not first:
        return None
    time.sleep(delay)
    second = read_once(driver)
    if not second:
        return None
    if first["map"] != second["map"] or first["flipped"] != second["flipped"]:
        return None
    return second


def find_board_element(driver):
    if CONFIG["site"] == "chess.com":
        selectors = (
            "wc-chess-board",
            "chess-board",
            "#board-layout-chessboard .board",
            "#board-layout-chessboard",
        )
    else:
        selectors = ("cg-board",)
    best, area = None, 0
    for sel in selectors:
        for el in driver.find_elements(By.CSS_SELECTOR, sel):
            try:
                width, height = el.size["width"], el.size["height"]
            except Exception:
                continue
            if width * height > area and width > 80:
                best, area = el, width * height
    return best


def _square_offset(board_el, algebraic: str, flipped: bool) -> tuple[int, int]:
    file = ord(algebraic[0]) - ord("a")
    rank = int(algebraic[1]) - 1
    col, row = (7 - file, rank) if flipped else (file, 7 - rank)
    width, height = board_el.size["width"], board_el.size["height"]
    jx, jy = random.uniform(-3, 3), random.uniform(-3, 3)
    if CONFIG["offset_from_center"]:
        dx = (col + 0.5) * width / 8 - width / 2 + jx
        dy = (row + 0.5) * height / 8 - height / 2 + jy
    else:
        dx = (col + 0.5) * width / 8 + jx
        dy = (row + 0.5) * height / 8 + jy
    return int(dx), int(dy)


def _board_in_view(driver, board_el) -> None:
    """Если доска частично за краем окна, клик по ней падает с MoveTargetOutOfBounds — прокручиваем."""
    try:
        driver.execute_script(
            "const r = arguments[0].getBoundingClientRect();"
            "if (r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth)"
            " arguments[0].scrollIntoView({block: 'center', inline: 'center'});", board_el)
    except Exception:  # noqa: BLE001
        pass


def click_square(driver, algebraic: str, flipped: bool, board_el=None) -> None:
    board_el = board_el or find_board_element(driver)
    if board_el is None:
        raise RuntimeError("элемент доски не найден")
    dx, dy = _square_offset(board_el, algebraic, flipped)
    ActionChains(driver).move_to_element_with_offset(board_el, dx, dy).click().perform()


def drag_move(driver, move: chess.Move, flipped: bool, board_el) -> None:
    """Ход перетаскиванием. Работает и тогда, когда после неудачного клика фигура осталась «выбранной»."""
    x1, y1 = _square_offset(board_el, chess.square_name(move.from_square), flipped)
    x2, y2 = _square_offset(board_el, chess.square_name(move.to_square), flipped)
    (ActionChains(driver)
     .move_to_element_with_offset(board_el, x1, y1)
     .click_and_hold()
     .pause(0.04)
     .move_to_element_with_offset(board_el, (x1 + x2) // 2, (y1 + y2) // 2)
     .pause(0.03)
     .move_to_element_with_offset(board_el, x2, y2)
     .pause(0.04)
     .release()
     .perform())


def click_promotion(driver, color: chess.Color, promotion: int) -> bool:
    letter = chess.piece_symbol(promotion)
    side = "w" if color == chess.WHITE else "b"
    name = PROMO_NAME[promotion]
    selectors = [
        f".promotion-piece.{side}{letter}",
        f".promotion-piece.{letter}",
        f"piece.{name}",
        f"#promotion-choice piece.{name}",
    ]
    deadline = time.time() + 2.0
    while time.time() < deadline:
        for sel in selectors:
            for el in driver.find_elements(By.CSS_SELECTOR, sel):
                try:
                    if el.is_displayed():
                        el.click()
                        return True
                except Exception:
                    continue
        time.sleep(0.1)
    return False


def play_move(driver, move: chess.Move, flipped: bool, color: chess.Color, mode: int = 0) -> None:
    """mode 0 — два клика; 1 — перетаскивание; 2 — Esc + перетаскивание (запасные способы при сбое)."""
    fast = bool(CONFIG.get("fast_poll"))
    board_el = find_board_element(driver)
    if board_el is None:
        raise RuntimeError("элемент доски не найден")
    _board_in_view(driver, board_el)
    if mode <= 0:
        click_square(driver, chess.square_name(move.from_square), flipped, board_el)
        time.sleep(random.uniform(0.02, 0.05) if fast else random.uniform(0.06, 0.16))
        click_square(driver, chess.square_name(move.to_square), flipped, board_el)
    else:
        if mode >= 2:
            try:
                ActionChains(driver).send_keys(Keys.ESCAPE).perform()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.05)
        drag_move(driver, move, flipped, board_el)
    if move.promotion and not click_promotion(driver, color, move.promotion):
        log("Окно превращения не найдено — выбери фигуру вручную")


def wait_board(driver, before: dict[str, str], target: dict[str, str], timeout: float, fast: bool) -> str:
    """Ждёт реакцию доски на наш ход: 'applied' — стоит ровно наш ход, 'changed' — позиция изменилась
    иначе (например, бот уже ответил), 'none' — доска не отреагировала."""
    end = time.time() + timeout
    changed_at: float | None = None
    while time.time() < end and not STOP.is_set():
        after = read_once(driver)
        if after:
            cur = after["map"]
            if cur == target:
                return "applied"
            if cur != before:
                if changed_at is None:
                    changed_at = time.time()
                elif time.time() - changed_at > 0.5:
                    return "changed"
            else:
                changed_at = None
        time.sleep(0.04 if fast else 0.1)
    return "changed" if changed_at is not None else "none"


BADGE_JS = r"""
const kind = arguments[0], items = arguments[1], flipped = arguments[2], remove = arguments[3];
try { (window.__caBadges || []).forEach(e => e.remove()); } catch (e) {}
window.__caBadges = [];
document.querySelectorAll(".ca-brill").forEach(e => e.remove());
if (remove) return true;
const sel = kind === "chess.com" ? "wc-chess-board, chess-board" : "cg-board";
let board = null, area = 0;
for (const n of document.querySelectorAll(sel)) {
  const r = n.getBoundingClientRect();
  if (r.width > 80 && r.width * r.height > area) { area = r.width * r.height; board = n; }
}
if (!board) return false;
const root = board.shadowRoot || board;
const sq = board.getBoundingClientRect().width / 8;
for (const it of items) {
  const col = flipped ? 7 - it.file : it.file;
  const row = flipped ? it.rank : 7 - it.rank;
  const cell = document.createElement("div");
  cell.className = "ca-brill";
  cell.style.cssText = "position:absolute;pointer-events:none;z-index:999;" +
    "left:" + (col * 12.5) + "%;top:" + (row * 12.5) + "%;width:12.5%;height:12.5%;";
  const b = document.createElement("div");
  if (!it.svg) b.textContent = it.text;
  if (it.type === "text") {
    b.style.cssText = "position:absolute;left:" + Math.round(sq * 0.03) + "px;top:" + Math.round(-sq * 0.05) + "px;" +
      "font:900 " + Math.round(sq * 0.42) + "px/1 Arial,Helvetica,sans-serif;color:" + it.bg + ";" +
      "text-shadow:-1px -1px 0 #000,1px -1px 0 #000,-1px 1px 0 #000,1px 1px 0 #000,0 2px 4px rgba(0,0,0,.6);";
  } else {
    const d = Math.round(sq * 0.34);
    const dx = Math.round(sq * 0.02), dy = Math.round(sq * 0.04);
    b.style.cssText = "position:absolute;right:" + dx + "px;top:" + dy + "px;width:" + d + "px;height:" + d + "px;" +
      "border-radius:50%;background:" + it.bg + ";color:#fff;display:flex;align-items:center;" +
      "justify-content:center;font:900 " + Math.round(d * 0.62) + "px/1 Arial,Helvetica,sans-serif;" +
      "letter-spacing:-0.06em;padding-bottom:" + Math.round(d * 0.04) + "px;box-sizing:border-box;" +
      "box-shadow:0 1px 2px rgba(0,0,0,.35);";
  }
  if (it.svg) {
    const NS = "http://www.w3.org/2000/svg";
    const g = document.createElementNS(NS, "svg");
    const side = Math.round(sq * 0.34 * 0.66);
    g.setAttribute("viewBox", it.svg.vb);
    g.setAttribute("width", side);
    g.setAttribute("height", side);
    g.style.cssText = "display:block;fill:#fff;pointer-events:none;";
    for (const d of it.svg.d) {
      const pth = document.createElementNS(NS, "path");
      pth.setAttribute("d", d);
      g.appendChild(pth);
    }
    b.appendChild(g);
  }
  cell.appendChild(b);
  try { b.animate([{transform: "scale(0)"}, {transform: "scale(1.25)"}, {transform: "scale(1)"}],
                  {duration: 260, easing: "ease-out"}); } catch (e) {}
  root.appendChild(cell);
  window.__caBadges.push(cell);
}
return true;
"""


def show_badges(driver, items: list, flipped: bool) -> None:
    """Рисует на доске значки (chip — кружок, text — «+N»/«−N» над фигурой). items: sq, type, text, bg."""
    try:
        site = "chess.com" if CONFIG["site"] == "chess.com" else "lichess"
        payload = [{"file": chess.square_file(i["sq"]), "rank": chess.square_rank(i["sq"]),
                    "type": i["type"], "text": i["text"], "bg": i["bg"],
                    "svg": i.get("svg")} for i in items]
        driver.execute_script(BADGE_JS, site, payload, bool(flipped), False)
    except Exception as exc:  # noqa: BLE001
        log("Значки не показаны:", exc)


def clear_brilliant_badge(driver) -> None:
    try:
        driver.execute_script(BADGE_JS, "", [], False, True)
    except Exception:
        pass


HINT_JS = r"""
const kind = arguments[0], items = arguments[1], flipped = arguments[2], remove = arguments[3];
try { document.querySelectorAll(".ca-arrows").forEach(e => e.remove()); } catch (e) {}
try { (window.__caArrows || []).forEach(e => e.remove()); } catch (e) {}
window.__caArrows = [];
if (remove) return true;
const sel = kind === "chess.com" ? "wc-chess-board, chess-board" : "cg-board";
let board = null, area = 0;
for (const n of document.querySelectorAll(sel)) {
  const r = n.getBoundingClientRect();
  if (r.width > 80 && r.width * r.height > area) { area = r.width * r.height; board = n; }
}
if (!board) return false;
const root = board.shadowRoot || board;
const NS = "http://www.w3.org/2000/svg";
const svg = document.createElementNS(NS, "svg");
svg.setAttribute("class", "ca-arrows");
svg.setAttribute("viewBox", "0 0 100 100");
svg.style.cssText = "position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;z-index:997;overflow:visible;";
const col = f => (flipped ? 7 - f : f), row = r => (flipped ? r : 7 - r);
function mk(tag, attrs) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  return e;
}
for (const it of items) {          // сначала подсветка клеток, потом стрелки, потом подписи
  if (!it.hl) continue;
  for (const [f, r] of [[it.ff, it.fr], [it.tf, it.tr]]) {
    svg.appendChild(mk("rect", {x: col(f) * 12.5, y: row(r) * 12.5, width: 12.5, height: 12.5,
                                fill: it.color, "fill-opacity": 0.32}));
  }
}
for (const it of items.slice().reverse()) {   // лучшая стрелка рисуется последней — сверху
  const x1 = (col(it.ff) + 0.5) * 12.5, y1 = (row(it.fr) + 0.5) * 12.5;
  const x2 = (col(it.tf) + 0.5) * 12.5, y2 = (row(it.tr) + 0.5) * 12.5;
  const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1, ux = dx / len, uy = dy / len;
  const head = it.w * 2.0, hw = it.w * 1.3;
  const sx = x1 + ux * 2.4, sy = y1 + uy * 2.4;
  const ex = x2 - ux * 0.8, ey = y2 - uy * 0.8;
  const bx = ex - ux * head, by = ey - uy * head;
  const g = mk("g", {opacity: it.op});
  g.appendChild(mk("line", {x1: sx, y1: sy, x2: bx, y2: by, stroke: it.color, "stroke-width": it.w,
                            "stroke-linecap": "round"}));
  g.appendChild(mk("polygon", {points: ex + "," + ey + " " + (bx - uy * hw) + "," + (by + ux * hw) + " " +
                                       (bx + uy * hw) + "," + (by - ux * hw), fill: it.color}));
  svg.appendChild(g);
}
for (const it of items) {
  if (!it.label) continue;
  const w = Math.max(6.4, it.label.length * 2.15 + 2), h = 4.3;
  const up = row(it.tr) < row(it.fr);     // стрелка идёт вверх — плашку кладём наверх клетки, чтобы не закрыть наконечник
  const x = col(it.tf) * 12.5 + 0.5, y = row(it.tr) * 12.5 + (up ? 0.5 : 12.5 - h - 0.5);
  svg.appendChild(mk("rect", {x: x, y: y, width: w, height: h, rx: 1.1, fill: "#14181f", "fill-opacity": 0.88,
                              stroke: it.color, "stroke-width": 0.35}));
  const t = mk("text", {x: x + w / 2, y: y + h / 2 + 1.1, "text-anchor": "middle", fill: "#fff",
                        "font-size": 3.1, "font-weight": 700, "font-family": "Arial,Helvetica,sans-serif"});
  t.textContent = it.label;
  svg.appendChild(t);
}
root.appendChild(svg);
window.__caArrows.push(svg);
return true;
"""

HINT_COLORS = ["#2ea043", "#3b82f6", "#e3a008", "#a855f7", "#94a3b8"]   # лучший, 2-й, 3-й …


def hint_label(c: dict) -> str:
    """Короткая подпись оценки для стрелки: +0.35, #3, -#2."""
    if c.get("label"):
        return str(c["label"])
    if c.get("mate") is not None:
        return ("#" if c["mate"] > 0 else "-#") + str(abs(c["mate"]))
    return f"{max(-99.0, min(99.0, c['cp'] / 100)):+.1f}"


def show_hint_arrows(driver, lines: list, flipped: bool) -> None:
    """Рисует на доске стрелки вариантов: зелёная — лучший ход, остальные — альтернативы с оценкой."""
    try:
        site = "chess.com" if CONFIG["site"] == "chess.com" else "lichess"
        items = []
        for i, c in enumerate(lines[:5]):
            m = c["move"]
            items.append({"ff": chess.square_file(m.from_square), "fr": chess.square_rank(m.from_square),
                          "tf": chess.square_file(m.to_square), "tr": chess.square_rank(m.to_square),
                          "color": HINT_COLORS[i], "w": 2.4 if i == 0 else 1.6,
                          "op": 0.92 if i == 0 else 0.62, "label": hint_label(c), "hl": i == 0})
        driver.execute_script(HINT_JS, site, items, flipped, False)
    except Exception as exc:  # noqa: BLE001
        log("Стрелки подсказки не показаны:", exc)


def clear_hint_arrows(driver) -> None:
    try:
        driver.execute_script(HINT_JS, "", [], False, True)
    except Exception:  # noqa: BLE001
        pass


def give_hints(driver, engine, board: chess.Board, flipped: bool, observed: dict[str, str],
               book_mv: chess.Move | None = None) -> list | None:
    """Считает подсказку в два этапа: быстрый вариант (≈0.25 с) рисуется сразу, затем уточнённый.
    Возвращает варианты (лучший первым), [] если движок не ответил, None если позиция на доске сменилась."""
    n = max(1, min(5, int(CONFIG.get("hint_lines", 3) or 3)))
    total = max(0.3, float(CONFIG.get("hint_time", 1.5) or 1.5))
    draw = bool(CONFIG.get("hint_arrows", True))
    stages = [0.25] + ([total] if total > 0.4 else [])

    def same_position() -> bool:
        chk = read_once(driver)
        return chk is None or chk["map"] == observed       # None — доска мигнула, считаем «без изменений»

    lines: list = []
    for k, think in enumerate(stages):
        if STOP.is_set() or (k and not same_position()):
            return None
        cands = _analyse_cands(board, engine, think, n)
        if not cands:
            if lines:
                break
            return []
        if not same_position():
            return None
        if book_mv is not None:
            hit = next((c for c in cands if c["move"] == book_mv), None)
            if hit is not None:
                cands.remove(hit)
                hit = dict(hit, label="книга")
            else:
                hit = {"move": book_mv, "mate": None, "cp": cands[0]["cp"], "pv": [book_mv], "label": "книга"}
            cands = ([hit] + cands)[:n]
        lines = cands
        if draw:
            show_hint_arrows(driver, lines, flipped)
        first = lines[0]
        UI.put(("best", f"{board.san(first['move'])}  ({first['move'].uci()})"))
        UI.put(("eval", eval_text(first)))
        UI.put(("mate", eval_text(first) if first.get("mate") is not None else "—"))
    return lines


def log_hints(board: chess.Board, lines: list) -> None:
    for i, c in enumerate(lines):
        try:
            tail = board.variation_san(c["pv"][:6])
        except Exception:  # noqa: BLE001
            tail = ""
        log(f"Подсказка {i + 1}: {board.san(c['move'])}  [{hint_label(c)}]   {tail}".rstrip())


def _pv_val(pt) -> int:
    return 100 if pt == chess.KING else PIECE_VAL.get(pt, 0)


# ---- значки оценки каждого хода -------------------------------------------

def _svg(*paths: str) -> dict:
    return {"vb": "0 0 24 24", "d": list(paths)}


ICON_STAR = _svg("M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z")
ICON_THUMB = _svg("M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 "
                  "7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23"
                  ".14-.47.14-.73v-2z")
ICON_CHECK = _svg("M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z")
ICON_BOOK = _svg("M21 5c-1.11-.35-2.33-.5-3.5-.5-1.95 0-4.05.4-5.5 1.5-1.45-1.1-3.55-1.5-5.5-1.5S2.45 4.9 1 6v14."
                 "65c0 .25.25.5.5.5.1 0 .15-.05.25-.05C3.1 20.45 5.05 20 6.5 20c1.95 0 4.05.4 5.5 1.5 1.35-.85 "
                 "3.8-1.5 5.5-1.5 1.65 0 3.35.3 4.75 1.05.1.05.15.05.25.05.25 0 .5-.25.5-.5V6c-.6-.45-1.25-.75-2"
                 "-1zm0 13.5c-1.1-.35-2.3-.5-3.5-.5-1.7 0-4.15.65-5.5 1.5V8c1.35-.85 3.8-1.5 5.5-1.5 1.2 0 2.4."
                 "15 3.5.5v11.5z")

# ключ: (текст, цвет, картинка или None). Картинка рисуется вместо текста.
CHIP_STYLE = {
    "brilliant":  ("!!", "#1baca6", None),
    "great":      ("!",  "#5c8bb0", None),        # сильный ход
    "best":       ("",   "#81b64c", ICON_STAR),
    "excellent":  ("",   "#96bc4b", ICON_THUMB),
    "good":       ("",   "#a3b86c", ICON_CHECK),
    "book":       ("",   "#a88865", ICON_BOOK),
    "inaccuracy": ("?!", "#d4ac0d", None),
    "mistake":    ("?",  "#f39c12", None),
    "blunder":    ("??", "#f1433c", None),
    "mate":       ("#",  "#8e44ad", None),
}
MATE_CP = 9000
_EVAL_CACHE: dict = {}


def _chip(key: str, sq: int) -> dict:
    text, bg, icon = CHIP_STYLE[key]
    return {"sq": sq, "type": "chip", "text": text or key, "bg": bg, "svg": icon, "key": key}


def _pos_full(engine, board: chess.Board):
    """(оценка лучшего хода, лучший ход, оценка второго хода или None, вся линия PV).

    Оценки — с точки зрения ходящего. Кэшируется по позиции и по выбранной точности (badge_time).
    """
    if board.is_game_over():
        return (-10000 if board.is_checkmate() else 0), None, None, []
    t = max(0.03, float(CONFIG.get("badge_time", 0.12)))
    key = (board.epd(), round(t, 3))
    hit = _EVAL_CACHE.get(key)
    if hit is not None:
        return hit
    infos = engine.analyse(board, chess.engine.Limit(time=t), multipv=2)
    if not isinstance(infos, list):
        infos = [infos]
    top = infos[0]
    cp = int(top["score"].relative.score(mate_score=10000))
    pv = top.get("pv") or []
    cp2 = int(infos[1]["score"].relative.score(mate_score=10000)) if len(infos) > 1 else None
    res = (cp, pv[0] if pv else None, cp2, list(pv))
    if len(_EVAL_CACHE) > 400:
        _EVAL_CACHE.clear()
    _EVAL_CACHE[key] = res
    return res


def pos_eval(engine, board: chess.Board):
    """(оценка лучшего хода, лучший ход, оценка второго хода или None) — с точки зрения ходящего."""
    return _pos_full(engine, board)[:3]


def move_sacrifice(board_before: chess.Board, move: chess.Move, pv_after: list) -> int:
    """Сколько материала отдаёт ходящий: наш ход + основная линия ответа (до нашего последнего хода)."""
    n = len(pv_after) - (len(pv_after) % 2)
    if n < 2:
        return 0
    mover = board_before.turn
    tmp = board_before.copy(stack=False)
    try:
        tmp.push(move)
        for m in pv_after[:n]:
            tmp.push(m)
    except Exception:  # noqa: BLE001
        return 0
    return max(0, material(board_before, mover) - material(tmp, mover))


def classify_move(engine, board_before: chess.Board, move: chess.Move) -> str | None:
    """Ключ значка для хода (board_before — позиция ДО хода) или None, если значок не нужен.

    Перед матом (в позиции до или после хода есть форсированный мат) — значка оценки нет,
    чтобы не показывать «зевки» там, где всё и так решено.
    """
    after = board_before.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return "mate"
    cp0, best, cp2, _pv0 = _pos_full(engine, board_before)   # с точки зрения ходящего
    cp1r, _b1, _c1, pv1 = _pos_full(engine, after)
    cp1 = -cp1r                                              # тоже с точки зрения ходящего
    if abs(cp0) >= MATE_CP or abs(cp1) >= MATE_CP:
        return None
    loss = max(0.0, win_pct(cp0) - win_pct(cp1))
    # «Гениальный»: жертва материала (≥2), оценка почти не падает, позиция не решена и не проиграна
    if loss < 2.5 and cp1 >= -50 and win_pct(cp0) < 92 and move_sacrifice(board_before, move, pv1) >= 2:
        return "brilliant"
    if move == best or loss < 0.5:
        # «Сильный ход»: единственный хороший ход — второй по силе заметно хуже,
        # а позиция ещё не решена
        if (move == best and cp2 is not None and 12 < win_pct(cp0) < 92
                and win_pct(cp0) - win_pct(cp2) >= float(CONFIG.get("great_gap", 12))):
            return "great"
        return "best"
    if loss < 2:
        return "excellent"
    if loss < 5:
        return "good"
    if loss < 10:
        return "inaccuracy"
    if loss < 20:
        return "mistake"
    return "blunder"


def move_items(engine, board: chess.Board, move: chess.Move, brilliant: bool = False,
               mate: bool = False, book: bool = False, rate: bool = True) -> list:
    """Значки для хода (board — позиция ДО хода). Не бросает исключений."""
    to = move.to_square
    if brilliant:
        return [_chip("brilliant", to)]
    if mate:
        return [_chip("mate", to)]
    if book:
        return [_chip("book", to)]
    if not rate or engine is None or not CONFIG.get("move_badges", True):
        return []
    try:
        key = classify_move(engine, board, move)
    except Exception as exc:  # noqa: BLE001
        log("Оценка хода для значка не удалась:", exc)
        return []
    return [_chip(key, to)] if key else []


def move_fx(driver, engine, board_before: chess.Board, move: chess.Move, brilliant: bool,
            note: str, flipped: bool, low: bool = False) -> bool:
    """Значок и звук для нашего хода. True, если на доске что-то нарисовано."""
    if not CONFIG.get("move_badges", True):
        if brilliant and CONFIG.get("sound_on", True):
            play_sound(str(CONFIG.get("brilliant_sound") or ""))
        return False
    items = move_items(engine, board_before, move, brilliant, note.startswith("Мат в"),
                       note == "книга" or note.startswith("Дебют") or _theory_badge(board_before, move),
                       rate=not low)
    if items:
        show_badges(driver, items, flipped)
    is_brill = brilliant or any(i.get("key") == "brilliant" for i in items)
    if is_brill and CONFIG.get("sound_on", True):
        play_sound(str(CONFIG.get("brilliant_sound") or ""))
    return bool(items)


def guard_move(engine, board: chess.Board, picked: tuple) -> tuple:
    """Страж зевков: если выбранный ход — явный зевок, играем лучший ход Stockfish."""
    try:
        move, _ev, note, brilliant = picked
        if brilliant or note.startswith("Мат в") or note == "книга" or note.startswith("Дебют"):
            return picked
        if classify_move(engine, board, move) != "blunder":
            return picked
        cp0, best, _cp2 = pos_eval(engine, board)
        if best is None or best == move or best not in board.legal_moves:
            return picked
        log(f"Страж зевков: {board.san(move)} — зевок, играю {board.san(best)}.")
        shown = max(-99.0, min(99.0, cp0 / 100))
        return best, f"{shown:+.2f}", "страж зевков", False
    except Exception as exc:  # noqa: BLE001
        log("Страж зевков не сработал:", exc)
        return picked


def pick_by_accuracy(engine, board: chess.Board, picked: tuple, hist: list, target: int):
    """Подгоняет ход под целевую точность партии (шкала 1–100, как в отчёте).

    Считает нужную точность этого хода так, чтобы средняя держалась около target,
    и берёт ближайший по точности вариант из топ-ходов Stockfish. Мат, решённые
    позиции и ходы, подставляющие мат, не трогает. Возвращает новый picked.
    """
    move, ev, note, brilliant = picked
    if target >= 100 or brilliant or note.startswith("Мат в") or note.startswith("Дебют"):
        return picked
    try:
        t = max(0.1, float(CONFIG.get("analyse_time", 0.35)))
        infos = engine.analyse(board, chess.engine.Limit(time=t), multipv=6)
        if not isinstance(infos, list):
            infos = [infos]
        cands: dict = {}
        for inf in infos:
            pv = inf.get("pv")
            if pv:
                cands[pv[0]] = int(inf["score"].relative.score(mate_score=10000))
        if not cands:
            return picked
        best_cp = next(iter(cands.values()))
        if abs(best_cp) >= MATE_CP:
            return picked  # мат или решённая позиция — играем как есть
        if move not in cands:
            try:
                inf = engine.analyse(board, chess.engine.Limit(time=t / 2), root_moves=[move])
                cands[move] = int(inf["score"].relative.score(mate_score=10000))
            except Exception:  # noqa: BLE001
                pass
        opts = []
        for m, cp in cands.items():
            if cp <= -MATE_CP:
                continue  # не подставляемся под мат
            loss = max(0.0, win_pct(best_cp) - win_pct(cp))
            opts.append((m, cp, loss, move_accuracy(loss)))
        if not opts:
            return picked
        need = target * (len(hist) + 1) - sum(hist) + random.uniform(-5.0, 5.0)
        cap = 10 + (100 - target) * 0.5          # за один ход теряем не больше этого (в % винрейта)
        ok = [o for o in opts if o[2] <= cap] or [min(opts, key=lambda o: o[2])]
        pick = min(ok, key=lambda o: abs(o[3] - need))
        hist.append(pick[3])
        if pick[0] == move:
            return picked
        sign = "" if pick[2] < 0.5 else f", −{pick[2]:.0f}%"
        return pick[0], eval_text({"mate": None, "cp": pick[1]}), f"Точность ~{target}%{sign}", False
    except Exception as exc:  # noqa: BLE001
        log("Подгонка под точность не удалась:", exc)
        return picked


def engine_ok(engine) -> bool:
    try:
        engine.ping()
        return True
    except Exception:  # noqa: BLE001
        return False


def restart_engine(old):
    """Stockfish упал или завис — запускаем заново. Возвращает новый движок или None."""
    log("Перезапускаю Stockfish…")
    try:
        old.quit()
    except Exception:  # noqa: BLE001
        pass
    try:
        path = ENGINE_PATH[0] or resolve_stockfish(str(CONFIG["stockfish"]))
        new = popen_engine(path)
        configure_engine(new)
        ENGINE_REF[0] = new
        log("Stockfish перезапущен.")
        return new
    except Exception as exc:  # noqa: BLE001
        log("Не удалось перезапустить Stockfish:", exc)
        return None


def emergency_move(board: chess.Board, engine):
    """Если выбрать ход не вышло — всё равно ходим: быстрый ход Stockfish или хотя бы любой легальный."""
    if engine is not None:
        try:
            picked = quick_move(board, engine)
            if picked:
                return picked[0], picked[1], "запасной ход", False
        except Exception:  # noqa: BLE001
            pass
    legal = list(board.legal_moves)
    if not legal:
        return None
    caps = [m for m in legal if board.is_capture(m)]
    return random.choice(caps or legal), "—", "аварийный ход (движок не ответил)", False


def match_legal(board: chess.Board, observed: dict[str, str]) -> chess.Move | None:
    for mv in board.legal_moves:
        board.push(mv)
        same = pieces_of(board) == observed
        board.pop()
        if same:
            return mv
    return None


def _diff(a: dict[str, str], b: dict[str, str]) -> int:
    return sum(1 for k in set(a) | set(b) if a.get(k) != b.get(k))


def _search(board: chess.Board, observed: dict[str, str], depth: int) -> list[chess.Move] | None:
    """Ищет цепочку из ≤depth ходов до наблюдаемой позиции; отсекает ветки по числу отличающихся клеток
    (один ход меняет не больше 4 клеток)."""
    for mv in list(board.legal_moves):
        board.push(mv)
        cur = pieces_of(board)
        if cur == observed:
            board.pop()
            return [mv]
        if depth > 1 and _diff(cur, observed) <= 4 * (depth - 1):
            sub = _search(board, observed, depth - 1)
            if sub:
                board.pop()
                return [mv] + sub
        board.pop()
    return None


def catch_up(board: chess.Board, observed: dict[str, str], deep: bool = False) -> bool:
    if pieces_of(board) == observed:
        return True

    mv = match_legal(board, observed)
    if mv is not None:
        log("На доске:", board.san(mv))
        board.push(mv)
        return True

    for mv1 in list(board.legal_moves):
        san1 = board.san(mv1)
        board.push(mv1)
        mv2 = match_legal(board, observed)
        if mv2 is not None:
            san2 = board.san(mv2)
            board.push(mv2)
            log(f"На доске: {san1} {san2}")
            return True
        board.pop()

    if deep:  # до 3 ходов подряд (лаг, цепочки премувов)
        seq = _search(board, observed, 3)
        if seq:
            sans = []
            for m in seq:
                sans.append(board.san(m))
                board.push(m)
            log("На доске:", " ".join(sans))
            return True
    return False


# -------------------------------------------------------------- игровой цикл

def play_loop(driver, engine, maia_engine=None) -> None:
    board = chess.Board()
    our_color: chess.Color | None = None
    desync_since: float | None = None
    hinted_fen: str | None = None
    result_announced = False
    warned_start = False
    misses = 0
    reported = False
    last_diag = 0.0
    last_len = -1
    in_book = False
    cur_open: str | None = None         # последнее распознанное название дебюта
    theory_over = False                 # теория уже закончилась (чтобы не писать в журнал дважды)
    badge_at: int | None = None
    acc_hist: list[float] = []          # точность наших ходов в этой партии (для целевой точности)
    mate_active = False
    deep_at = 0.0
    premove_fen: tuple | None = None
    premove_info: dict | None = None
    hint_shown = False                  # на доске нарисованы стрелки подсказки
    fail_streak = 0                     # сколько раз подряд ход не прошёл на доске
    wait_fen: str | None = None         # позиция, в которой ждём соперника (сторож очереди хода)
    wait_since = 0.0
    wait_check = 0.0

    set_state("Жду начальную позицию…")
    while not STOP.is_set():
        if RECONF.is_set():
            RECONF.clear()
            try:
                configure_engine(engine)
            except Exception as exc:
                log("Не удалось применить настройки движка:", exc)
            if maia_engine is not None:
                try:
                    w_cfg = str(CONFIG.get("maia_weights") or "").strip().strip('"')
                    m_elo = int(CONFIG.get("maia_elo") or 1500)
                    if (w_cfg, m_elo) != MAIA_APPLIED[0]:
                        if not (w_cfg and os.path.isfile(w_cfg)):
                            set_state("Меняю веса Maia…")
                            MAIA_W_AUTO[0] = maia_weights_for(m_elo) or MAIA_W_AUTO[0]
                        configure_maia(maia_engine)
                except Exception as exc:
                    log("Не удалось применить настройки Maia:", exc)

        if REPORT_REQ.is_set():
            REPORT_REQ.clear()
            make_report(board, our_color or chess.WHITE)

        fast = bool(CONFIG.get("fast_poll"))
        idle = 0.05 if fast else 0.15

        seen = read_settled(driver, 0.04 if fast else 0.12)
        if seen is None:
            misses += 1
            if misses > 20 and time.time() - last_diag > 6:
                last_diag = time.time()
                log("Доска не читается:", diagnose(driver))
            if misses > 60:
                try:
                    driver.title  # noqa: B018 — проверка, что браузер жив
                except Exception:
                    log("Браузер закрыт.")
                    return
                misses = 0
            nap(idle)
            continue
        misses = 0

        observed = seen["map"]
        flipped = seen["flipped"]

        # сайт мог нарисовать наш премув как уже сделанный ход — это не рассинхрон
        if premove_info is not None and premove_status(board, premove_info) == "on":
            rem = premove_info["replies"][(len(board.move_stack) - premove_info["n"]) // 2:]
            for j in range(1, len(rem) + 1):
                if observed == premove_view(board, rem[:j]):
                    observed = pieces_of(board)
                    break

        if observed == START_PIECES and pieces_of(board) != START_PIECES:
            if CONFIG.get("auto_report", True) and not reported and len(board.move_stack) >= 4:
                make_report(board, our_color or chess.WHITE)
            reported = False
            if badge_at is not None:
                clear_brilliant_badge(driver)
                badge_at = None
            mate_active = False
            if hint_shown:
                clear_hint_arrows(driver)
                hint_shown = False
            fail_streak = 0
            acc_hist.clear()
            premove_fen = None
            premove_info = None
            cur_open = None
            theory_over = False
            UI.put(("opening", "—"))
            board.reset()
            our_color = None
            hinted_fen = None
            result_announced = False
            desync_since = None
            warned_start = False
            log("Новая партия.")

        if our_color is None:
            if observed != START_PIECES:
                any_pos = bool(CONFIG.get("any_position", True))
                if not (any_pos and setup_board(board, driver, observed, flipped)):
                    if not warned_start:
                        log("Не удалось разобрать позицию на доске." if any_pos else
                            "На доске не начальная позиция. Зайди в новую партию и подожди старт.")
                        warned_start = True
                    nap(0.8)
                    continue
            our_color = chess.BLACK if flipped else chess.WHITE
            log("Ты играешь", "чёрными." if our_color == chess.BLACK else "белыми.")
            UI.put(("color", "чёрные" if our_color == chess.BLACK else "белые"))
            op = OPENINGS.get(str(CONFIG.get("opening") or ""))
            if op and op["color"] != ("w" if our_color == chess.WHITE else "b"):
                log(f"Дебют «{CONFIG['opening']}» рассчитан на другой цвет — книга не используется.")
            elif op:
                log(f"Дебют: {CONFIG['opening']}")
        elif observed == START_PIECES and not board.move_stack:
            new_color = chess.BLACK if flipped else chess.WHITE
            if new_color != our_color:
                our_color = new_color
                hinted_fen = None
                log("Доска перевернулась — теперь ты играешь", "чёрными." if our_color == chess.BLACK else "белыми.")
                UI.put(("color", "чёрные" if our_color == chess.BLACK else "белые"))

        synced = catch_up(board, observed)
        if not synced:
            now = time.time()
            if desync_since is None:
                desync_since = now
                deep_at = 0.0
            # глубокий поиск (до 3 ходов подряд) — сразу и повторно каждые 0.25 с, пока позиция не сойдётся
            if now - deep_at > 0.25:
                deep_at = now
                synced = catch_up(board, observed, deep=True)
        if not synced:
            if now - desync_since > (0.6 if CONFIG.get("any_position", True) else 4):
                mine = pieces_of(board)
                diff_sq = sorted(k for k in set(mine) | set(observed) if mine.get(k) != observed.get(k))
                log("Рассинхрон, отличаются клетки:", ", ".join(diff_sq[:10]) or "—")
                if CONFIG.get("any_position", True) and setup_board(board, driver, observed, flipped):
                    log("Позиция заново прочитана с доски.")
                    set_state("Позиция синхронизирована")
                    premove_info = None
                    premove_fen = None
                    hinted_fen = None
                    desync_since = None
                    last_len = -1
                else:
                    log("Рассинхрон. Начни партию заново с начальной позиции.")
                    set_state("Рассинхрон")
                    desync_since = now
            nap(0.05)
            continue
        desync_since = None

        if premove_info is not None:
            pst = premove_status(board, premove_info)
            if pst == "off":
                if board.turn != our_color:
                    premove_info = None  # соперник отклонился, всё уже сыграно/сброшено сайтом
            else:
                played_n = len(board.move_stack) - premove_info["n"]
                for j in range(premove_info["logged"], played_n // 2):
                    log("Премув сыграл:", premove_info["sans"][j])
                premove_info["logged"] = max(premove_info["logged"], played_n // 2)
                if pst == "done":
                    premove_info = None

        if badge_at is not None and len(board.move_stack) > badge_at:
            clear_brilliant_badge(driver)
            badge_at = None

        if len(board.move_stack) != last_len:
            if hint_shown:
                clear_hint_arrows(driver)
                hint_shown = False
            prev_len_ = last_len
            last_len = len(board.move_stack)
            if (CONFIG.get("move_badges", True) and prev_len_ >= 0 and last_len == prev_len_ + 1
                    and board.turn == our_color):
                try:  # только что сходил соперник — оцениваем его ход
                    b0 = board.copy()
                    mv0 = b0.pop()
                    opp_low = is_low_time(driver)  # в цейтноте анализ пропускаем (кроме мата)
                    opp_items = move_items(engine, b0, mv0, mate=board.is_checkmate(),
                                           book=_theory_badge(b0, mv0), rate=not opp_low)
                    if opp_items:
                        show_badges(driver, opp_items, flipped)
                        badge_at = last_len
                except Exception as exc:  # noqa: BLE001
                    log("Значок хода соперника не показан:", exc)
            try:
                txt = board.root().variation_san(board.move_stack) if last_len else "—"
            except Exception:
                txt = "—"
            UI.put(("moves", txt if len(txt) <= 320 else "… " + txt[-318:]))
            UI.put(("pgn", txt))
            UI.put(("fen", board.fen()))
            if CONFIG.get("show_opening", True) or CONFIG.get("theory_any", True):
                nm = theory_name(board)
                if nm:
                    cur_open, theory_over = nm, False
                    UI.put(("opening", nm))
                elif cur_open and not theory_over and last_len > 0:
                    theory_over = True
                    log(f"Теория закончилась на ходу {(last_len + 1) // 2}: {cur_open}.")
                    UI.put(("opening", f"{cur_open} · вне теории"))

        if board.is_game_over():
            if not result_announced:
                log("Партия окончена:", board.result())
                set_state(f"Партия окончена: {board.result()}")
                result_announced = True
                if CONFIG.get("auto_report", True) and not reported:
                    make_report(board, our_color)
                    reported = True
            nap(0.5)
            continue

        if board.turn != our_color:
            hinted_fen = None
            set_state("Ход соперника…")
            # сторож: позиция не меняется, а по часам/подсветке очередь наша → очередь определилась неверно
            cur_fen = board.fen()
            if cur_fen != wait_fen:
                wait_fen, wait_since, wait_check = cur_fen, time.time(), 0.0
            elif premove_info is None and time.time() - wait_since > 2.5 and time.time() - wait_check > 1.5:
                wait_check = time.time()
                who = infer_turn(read_meta(driver), observed, our_color)
                if who == our_color:
                    board.turn = our_color
                    if board.is_valid():
                        log("Очередь хода исправлена: по часам/подсветке ходить нам.")
                        wait_fen = None
                        hinted_fen = None
                        continue
                    board.turn = not our_color
            lt_on = bool(CONFIG.get("lowtime_premove", True))
            acc_on = int(CONFIG.get("target_accuracy", 100)) < 100  # при целевой точности премувы только в цейтноте
            if CONFIG.get("auto_play") and ((CONFIG.get("premove") and not acc_on) or lt_on) and premove_info is None:
                low = lt_on and is_low_time(driver)
                if low or (CONFIG.get("premove") and not acc_on):
                    key = (board.fen(), low)
                    if key != premove_fen:
                        premove_fen = key
                        pm = None
                        try:
                            pm = choose_premove(board, engine, our_color, low=low)
                        except Exception as exc:  # noqa: BLE001
                            log("Премув не посчитан:", exc)
                        if pm and not STOP.is_set():
                            chk = read_settled(driver, 0.03)
                            # соперник мог уже сходить, пока считали — тогда не кликаем
                            if chk and chk["map"] == observed and chk["flipped"] == flipped:
                                placed: list = []
                                try:
                                    opp_san = board.san(pm[0][1])
                                    for k, st in enumerate(pm):
                                        if k:
                                            time.sleep(0.05)
                                        play_move(driver, st[0], flipped, our_color)
                                        placed.append(st)
                                except Exception as exc:  # noqa: BLE001
                                    log("Премув не удался:", exc)
                                if placed:
                                    line: list = []
                                    for st in placed:
                                        line += [st[1], st[0]]
                                    premove_info = {"n": len(board.move_stack), "line": line,
                                                    "replies": [st[0] for st in placed],
                                                    "sans": [st[2] for st in placed], "logged": 0}
                                    log(f"Премув{' [цейтнот]' if low else ''}: "
                                        f"{', '.join(st[2] for st in placed)} "
                                        f"(если соперник сыграет {opp_san})")
            nap(idle)
            continue

        wait_fen = None
        if premove_info is not None:
            pi = premove_info
            played_n = len(board.move_stack) - pi["n"]
            if premove_status(board, pi) == "on" and played_n % 2 == 1:
                # соперник сыграл ожидаемое — ждём, пока сайт выполнит очередной премув цепочки
                nxt = pi["replies"][played_n // 2]
                target = board.copy()
                target.push(nxt)
                tmap = pieces_of(target)
                end = time.time() + 0.8
                done = False
                while time.time() < end and not STOP.is_set():
                    after = read_once(driver)
                    if after and after["map"] == tmap:
                        try:   # значок (теория / оценка / бриллиант) и для хода-премува
                            if move_fx(driver, engine, board, nxt, False, "", flipped, is_low_time(driver)):
                                badge_at = len(board.move_stack) + 1
                        except Exception as exc:  # noqa: BLE001
                            log("Значок премува не показан:", exc)
                        board.push(nxt)
                        done = True
                        break
                    time.sleep(0.03)
                if done:
                    continue  # лог и очистка цепочки — после синхронизации
                premove_info = None  # премув не сыграл — ходим сами
            else:
                premove_info = None
                # ход другой: сайт мог выполнить премув сам, если он легален — даём ему шанс
                time.sleep(0.3)
                continue

        fen = board.fen()
        if fen == hinted_fen:
            nap(0.25)
            continue

        if not CONFIG.get("auto_play"):
            hinted_fen = fen            # одна подсказка на позицию, даже если расчёт не вышел — не зацикливаемся
            try:
                hint_book = book_move(board, our_color)
            except Exception:  # noqa: BLE001
                hint_book = None
            set_state("Считаю подсказку…")
            lines = give_hints(driver, engine, board, flipped, observed, hint_book)
            if lines is None:           # позиция на доске уже сменилась
                hinted_fen = None
                continue
            if not lines:               # движок молчит: проверяем, жив ли он
                if not engine_ok(engine):
                    engine = restart_engine(engine) or engine
                hinted_fen = None
                nap(0.5)
                continue
            top = lines[0]
            hint_shown = bool(CONFIG.get("hint_arrows", True))
            log_hints(board, lines)
            if top.get("mate") is not None and top["mate"] > 0:
                if not mate_active:
                    mate_active = True
                    log(f"Stockfish нашёл: мат в {top['mate']}")
                    if CONFIG.get("mate_sound_on", True):
                        play_sound(str(CONFIG.get("mate_sound") or ""), "mate")
            else:
                mate_active = False
            set_state("Подсказка готова")
            nap(0.2)
            continue

        low_now = (bool(CONFIG.get("lowtime_premove", True)) and bool(CONFIG.get("auto_play"))
                   and is_low_time(driver))
        if low_now and not CONFIG.get("lowtime_fallback", True):
            set_state("Цейтнот: жду премув")
            nap(idle)
            continue

        try:
            bm = book_move(board, our_color)
        except Exception as exc:  # noqa: BLE001
            log("Книга дебютов не сработала:", exc)
            bm = None
        if bm is not None:
            in_book = True
            picked = (bm, "книга", f"Дебют: {CONFIG.get('opening')}", False)
        else:
            if in_book:
                in_book = False
                log("Вышел из дебютной книги — дальше играет движок.")
            picked = None
            try:
                if low_now:
                    set_state("Цейтнот: быстрый ход")
                    picked = quick_move(board, engine)
                else:
                    set_state("Думаю…")
                    picked = choose_move(board, engine, maia_engine)
            except Exception as exc:  # noqa: BLE001
                log("Ошибка при выборе хода:", exc)
                if maia_engine is not None and not isinstance(exc, chess.engine.EngineTerminatedError):
                    log("Maia отключена — дальше играет Stockfish.")
                    maia_engine = None
            if picked is None and not board.is_game_over():
                # движок молчит (упал / завис): перезапускаем и всё равно делаем ход
                if not engine_ok(engine):
                    engine = restart_engine(engine) or engine
                picked = emergency_move(board, engine)
                if picked is not None:
                    log("Ход выбран запасным способом:", board.san(picked[0]))
        if picked is None:
            nap(0.3)
            continue
        tgt = int(CONFIG.get("target_accuracy", 100))
        if tgt < 100 and not low_now and engine is not None:
            picked = pick_by_accuracy(engine, board, picked, acc_hist, tgt)
        elif (CONFIG.get("blunder_guard", True) and engine is not None and not low_now and bm is None
                and len(board.move_stack) >= 8          # в дебюте зевки редки — не тратим время
                and not picked[2].startswith("Maia ✓")  # ход Maia уже проверен Stockfish'ем
                and str(CONFIG.get("style")) != "human" and float(CONFIG.get("blunder_chance", 0) or 0) <= 0):
            picked = guard_move(engine, board, picked)
        move, ev, note, brilliant = picked
        if note.startswith("Мат в"):
            if not mate_active:
                mate_active = True
                log(f"Stockfish нашёл: {note}")
                if CONFIG.get("mate_sound_on", True):
                    play_sound(str(CONFIG.get("mate_sound") or ""), "mate")
        else:
            mate_active = False
        UI.put(("eval", ev))
        UI.put(("mate", ev if "мат" in ev else "—"))
        UI.put(("best", f"{board.san(move)}  ({move.uci()})"))
        note_txt = f"  [{note}]" if note else ""
        if brilliant:
            note_txt += "  [БРИЛЛИАНТ]"

        lo = float(CONFIG["min_think"])
        hi = float(CONFIG["max_think"])
        if lo > hi:
            lo, hi = hi, lo
        if low_now:
            pass  # цейтнот: без пауз
        elif CONFIG.get("human_pacing"):
            nap(human_delay(board, move, lo, hi, book=bm is not None))
        else:
            nap(random.uniform(lo, hi))
        if STOP.is_set():
            return
        seen2 = None
        for _ in range(5):              # доска могла мигнуть — перечитываем, а не бросаем ход
            seen2 = read_settled(driver, 0.04 if fast else 0.12)
            if seen2 is not None or STOP.is_set():
                break
            time.sleep(0.05)
        if seen2 is None or seen2["map"] != observed:
            continue
        if seen2["flipped"] != flipped:
            continue  # доска перевернулась — перечитаем на следующем круге

        log(f"Играю: {board.san(move)}   ({move.uci()})   оценка {ev}{note_txt}")
        target = board.copy()
        target.push(move)
        target_map = pieces_of(target)
        status = "none"
        for attempt in range(3):
            if STOP.is_set():
                return
            # после неудачи фигура могла остаться «выбранной» — второй клик по ней снял бы выбор,
            # поэтому в следующий раз сразу тащим, а не кликаем
            mode = min(2, attempt + (1 if fail_streak else 0))
            try:
                play_move(driver, move, flipped, our_color, mode)
            except Exception as exc:  # noqa: BLE001
                log(f"Клик не удался (попытка {attempt + 1}):", exc)
                nap(0.2)
                continue
            status = wait_board(driver, observed, target_map, 1.6 if fast else 2.5, fast)
            if status != "none":
                break
            log(f"Ход не прошёл (попытка {attempt + 1}) — "
                f"{'пробую перетащить фигуру' if mode == 0 else 'сбрасываю выбор и тащу ещё раз'}.")

        if status == "applied":
            shown = move_fx(driver, engine, board, move, brilliant, note, flipped, low_now)
            board.push(move)
            hinted_fen = None
            fail_streak = 0
            if shown:
                badge_at = len(board.move_stack)
        elif status == "changed":
            fail_streak = 0             # позиция сменилась (бот уже ответил) — синхронизирует catch_up
        elif not STOP.is_set():
            fail_streak += 1
            log(f"Ход на доске не появился (подряд: {fail_streak}). "
                "Проверь, что окно браузера не свёрнуто и поверх доски нет всплывающих окон.")
            who = infer_turn(read_meta(driver), observed, our_color)
            if who is not None and who != our_color:
                board.turn = not our_color
                log("По часам/подсветке сейчас ход соперника — жду его.")
            if fail_streak % 3 == 0:
                log("Доска:", diagnose(driver))
            nap(min(2.0, 0.3 * fail_streak))


def warm_up(engine, maia_engine) -> None:
    """Первый запрос к движку долгий (выделение хэша, загрузка нейросети lc0) — делаем его заранее."""
    for name, eng, how in (("Stockfish", engine, lambda e: e.analyse(chess.Board(), chess.engine.Limit(time=0.05))),
                           ("Maia", maia_engine, lambda e: e.play(chess.Board(), chess.engine.Limit(nodes=1)))):
        if eng is None:
            continue
        try:
            t = time.time()
            how(eng)
            log(f"{name} прогрет за {time.time() - t:.1f} с")
        except Exception as exc:  # noqa: BLE001
            log(f"Прогрев {name} не удался:", exc)


def worker() -> None:
    engine = None
    maia_engine = None
    driver = None
    try:
        set_state("Проверяю движки…")
        start_theory_loading()
        engine_path = resolve_stockfish(str(CONFIG["stockfish"]))
        ENGINE_PATH[0] = engine_path
        engine = popen_engine(engine_path)
        ENGINE_REF[0] = engine
        configure_engine(engine)

        # Maia (опционально)
        want_maia = bool(CONFIG.get("use_maia")) or str(CONFIG.get("style")) == "maia"
        if want_maia:
            w = str(CONFIG.get("maia_weights") or "").strip().strip('"')
            if not (w and os.path.isfile(w)):
                set_state("Готовлю Maia (веса)…")
                MAIA_W_AUTO[0] = maia_weights_for(int(CONFIG.get("maia_elo") or 1500)) or ""
            else:
                MAIA_W_AUTO[0] = ""
            maia_path = resolve_maia(str(CONFIG.get("maia") or ""))
            if maia_path:
                try:
                    # Для Maia3: можно передать доп. аргументы через список
                    cmd: str | list[str] = maia_path
                    base = os.path.basename(maia_path).lower()
                    if "maia3" in base and "uci" not in base:
                        # preset-скрипты (maia3-5m) уже содержат модель
                        cmd = maia_path
                    maia_engine = popen_engine(cmd)
                    configure_maia(maia_engine)
                    log("Maia готова. Stockfish включится только при мате или крупном выигрыше материала.")
                except Exception as exc:
                    log("Не удалось запустить Maia:", exc)
                    maia_engine = None
            else:
                log("Maia не найдена. Укажи путь к lc0.exe / maia3-uci в настройках.")
                log("Будет использоваться только Stockfish.")

        set_state("Прогреваю движки…")
        warm_up(engine, maia_engine)
        set_state("Открываю браузер…")
        driver = create_driver()
        if CONFIG["site"] == "chess.com":
            driver.get("https://www.chess.com/play/computer")
        else:
            driver.get("https://lichess.org")

        auto = bool(CONFIG.get("auto_start", True))
        if auto:
            log("Браузер открыт. Начни партию — бот стартует сам, как увидит начальную позицию.")
            set_state("Жду начальную позицию на доске…")
        else:
            log("Браузер открыт. Начни партию (начальная позиция), затем нажми «2. Начать партию».")
            set_state("Жду: начни партию и нажми «2. Начать партию»")
        UI.put(("ready",))
        t_hint = time.time()
        while not GO.is_set() and not STOP.is_set():
            if auto:
                st = read_settled(driver)
                any_ok = (CONFIG.get("any_position", True) and st is not None
                          and "K" in st["map"].values() and "k" in st["map"].values())
                if st and (st["map"] == START_PIECES or any_ok):
                    log("Позиция на доске найдена — стартую.")
                    UI.put(("autostarted",))
                    break
                if time.time() - t_hint > 8:
                    t_hint = time.time()
                    log("Жду начальную позицию. Доска:", diagnose(driver))
            elif time.time() - t_hint > 10:
                t_hint = time.time()
                log("Жду нажатия «2. Начать партию»…")
            time.sleep(0.3)
        if not STOP.is_set():
            log("Работает.")
            play_loop(driver, engine, maia_engine)
    except Exception as exc:  # noqa: BLE001
        log("Ошибка:", exc)
    finally:
        log("Остановлено.")
        if ENGINE_REF[0] is not None and ENGINE_REF[0] is not engine:
            try:
                ENGINE_REF[0].quit()        # перезапущенный после сбоя Stockfish
            except Exception:
                pass
        ENGINE_REF[0] = None
        if maia_engine is not None:
            try:
                maia_engine.quit()
            except Exception:
                pass
        if engine is not None:
            try:
                engine.quit()
            except Exception:
                pass
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        UI.put(("stopped",))


# ------------------------------------------------------------------ настройки

def load_settings() -> None:
    if not os.path.isfile(SETTINGS_FILE):
        return
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        log("Не прочитал настройки:", exc)
        return
    for key in CONFIG:
        if key in data:
            CONFIG[key] = data[key]
    if CONFIG.get("style") not in STYLE_LABELS:
        CONFIG["style"] = "best"
    if CONFIG.get("mode") not in MODE_NAMES:
        CONFIG["mode"] = "Свой"
    if CONFIG.get("opening") not in OPENINGS:
        CONFIG["opening"] = ""
    THEMES["Своя"] = build_custom_theme()
    if CONFIG.get("theme") not in THEMES:
        CONFIG["theme"] = "Новый год"


def save_settings() -> None:
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(CONFIG, f, ensure_ascii=False, indent=2)


def _num(text: str) -> float:
    return float(str(text).strip().replace(",", "."))


# ----------------------------------------------------------------------- GUI

def _hex_rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _lerp(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    a, b = _hex_rgb(c1), _hex_rgb(c2)
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _days_word(n: int) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return "день"
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return "дня"
    return "дней"


# Роли цветов: BG фон, PANEL панели/журнал, CARD поля и кнопки, CARD_H их hover,
# LINE линии, SNOW основной текст, MUTED второстепенный, ACCENT акцент (значения,
# заголовки), BLUE ссылки, GREEN/GREEN_H главная кнопка и «вкл», RED/RED_H «Стоп»,
# OFF выключенный переключатель, LIVE точка «работает», LOGFG текст журнала,
# SEL выделение, ERR ошибка. Внутри одной темы все значения должны различаться.
def _pal(**kw) -> dict:
    return kw


def _hex_ok(t: str) -> bool:
    t = str(t).strip()
    if len(t) != 7 or t[0] != "#":
        return False
    try:
        int(t[1:], 16)
        return True
    except ValueError:
        return False


def _uniq(pal: dict) -> dict:
    """Все цвета палитры должны различаться (перекраска виджетов идёт по значению цвета)."""
    seen: set[str] = set()
    for k, val in list(pal.items()):
        v = str(val).lower()
        while v in seen:
            r, g, b = _hex_rgb(v)
            b = b + 1 if b < 255 else b - 1
            v = "#%02x%02x%02x" % (r, g, b)
        seen.add(v)
        pal[k] = v
    return pal


def auto_pal(bg, snow, accent, blue, green, red="#d6455d", live="#4fe0a0") -> dict:
    """Полная палитра из нескольких основных цветов."""
    return _uniq(dict(
        BG=bg, PANEL=_lerp(bg, snow, .06), CARD=_lerp(bg, snow, .12), CARD_H=_lerp(bg, snow, .20),
        LINE=_lerp(bg, snow, .26), SNOW=snow, MUTED=_lerp(snow, bg, .45), ACCENT=accent, BLUE=blue,
        GREEN=green, GREEN_H=_lerp(green, "#ffffff", .2), RED=red, RED_H=_lerp(red, "#ffffff", .2),
        OFF=_lerp(bg, snow, .19), LIVE=live, LOGFG=_lerp(snow, bg, .12), SEL=_lerp(bg, accent, .35),
        ERR=_lerp(red, "#ffffff", .38)))


FX_PRESETS = ["Нет", "Звёзды", "Снег", "Дождь", "Искры", "Лепестки", "Листья", "Пузыри", "Песок", "Сияние"]


def make_gen(fx: str, grad: list, col: str, n: int, fxover: dict | None = None, **extra) -> dict:
    """Описание анимированной шапки: градиент + эффект (+ солнце, холмы, молния)."""
    g: dict = {"grad": list(grad)}
    n = int(n)
    g0 = grad[0]
    if fx == "Звёзды":
        g["stars"] = n
    elif fx == "Снег":
        g["fx"] = dict(kind="fall", shape="oval", n=n, cols=[col, _lerp(col, g0, .4)], size=(1, 3.2),
                       vx=(-.2, .2), vy=(.4, 1.5), sway=.35)
    elif fx == "Дождь":
        g["fx"] = dict(kind="fall", shape="line", n=n, cols=[col, _lerp(col, g0, .4)], size=(1, 1),
                       vx=(-.9, -.5), vy=(6, 10), sway=0)
    elif fx == "Искры":
        g["fx"] = dict(kind="rise", shape="oval", n=n, cols=[col, _lerp(col, "#ffffff", .4), _lerp(col, "#ff3a1a", .5)],
                       size=(1, 2.6), vx=(-.3, .3), vy=(-2.0, -.7), sway=.5)
    elif fx == "Лепестки":
        g["fx"] = dict(kind="fall", shape="petal", n=n, cols=[col, _lerp(col, "#ffffff", .35)], size=(2.2, 4.2),
                       vx=(.1, .5), vy=(.5, 1.2), sway=.7)
    elif fx == "Листья":
        g["fx"] = dict(kind="fall", shape="petal", n=n,
                       cols=[col, _lerp(col, "#c2432a", .55), _lerp(col, "#f2d04b", .5)], size=(2.6, 4.6),
                       vx=(.1, .6), vy=(.6, 1.4), sway=.8)
    elif fx == "Пузыри":
        g["fx"] = dict(kind="rise", shape="ring", n=n, cols=[col, _lerp(col, g0, .3)], size=(2, 5),
                       vx=(-.1, .1), vy=(-1.1, -.4), sway=.3)
    elif fx == "Песок":
        g["fx"] = dict(kind="fall", shape="oval", n=n, cols=[col, _lerp(col, g0, .4)], size=(.8, 1.6),
                       vx=(3, 6), vy=(.05, .4), sway=.2)
    elif fx == "Сияние":
        g["stars"] = max(0, n)
        g["aurora"] = [col, _lerp(col, "#3aa6ff", .6), _lerp(col, "#a56bff", .6)]
    if fxover and "fx" in g:
        g["fx"].update(fxover)
    g.update(extra)
    return g


CUSTOM_COLOR_KEYS = ("bg", "snow", "accent", "blue", "green", "red", "g1", "g2", "title", "fxcol")
CUSTOM_DEFAULT = dict(bg="#101820", snow="#e8eef5", accent="#ffb454", blue="#5aa9e6", green="#2f9e6a",
                      red="#c8414b", g1="#0a1018", g2="#1f3a5a", title="#ffffff", fxcol="#ffffff",
                      fx="Звёзды", fxn="40", sub="Моя тема")


THEME_ORDER = ["Новый год", "Космос", "Матрица", "Синтвейв", "Океан", "Сакура", "Светлячки", "Шахматы",
               "Закат", "Огонь", "Дождь", "Сияние", "Осень", "Пустыня", "Киберпанк",
               "Лаванда", "Мята", "Бумага", "Графит", "Своя"]

THEMES: dict[str, dict] = {
    "Новый год": dict(scene="newyear", light=False, sub="", tcol="#eaf4ff", scol="#f2c14e", pal=_pal(
        BG="#0b1622", PANEL="#10202f", CARD="#18304a", CARD_H="#22405f", LINE="#24425f",
        SNOW="#eaf4ff", MUTED="#7f98b3", ACCENT="#f2c14e", BLUE="#5aa9e6", GREEN="#2f9e6a",
        GREEN_H="#3cb87d", RED="#c8414b", RED_H="#e25a65", OFF="#2b4560", LIVE="#4fe0a0",
        LOGFG="#cfe3f5", SEL="#2f5173", ERR="#ff8a80")),
    "Космос": dict(scene="space", light=False, sub="Расчёт на орбите", tcol="#e9e4ff", scol="#b794ff", pal=_pal(
        BG="#0a0716", PANEL="#130e26", CARD="#1d1638", CARD_H="#2a2050", LINE="#34296a",
        SNOW="#e9e4ff", MUTED="#8f86b8", ACCENT="#b794ff", BLUE="#6cc4ff", GREEN="#6c4bd8",
        GREEN_H="#8363f0", RED="#d6456b", RED_H="#ef5f85", OFF="#32285a", LIVE="#5eead4",
        LOGFG="#cfc8f5", SEL="#3d2f78", ERR="#ff8a9a")),
    "Матрица": dict(scene="matrix", light=False, sub="Wake up, Neo… e4", tcol="#c8ffd9", scol="#5dff9a", pal=_pal(
        BG="#030b06", PANEL="#071810", CARD="#0d2a1a", CARD_H="#143d27", LINE="#145a32",
        SNOW="#c8ffd9", MUTED="#4f8f68", ACCENT="#5dff9a", BLUE="#46d4c8", GREEN="#0f9d58",
        GREEN_H="#19c06f", RED="#d1475a", RED_H="#ea6174", OFF="#143524", LIVE="#a6ffc4",
        LOGFG="#9fe8b8", SEL="#1d6b43", ERR="#ff8f9c")),
    "Синтвейв": dict(scene="synth", light=False, sub="Ретро-ходы под неоновым солнцем", tcol="#fbe9ff", scol="#ffd23f", pal=_pal(
        BG="#0f0221", PANEL="#190535", CARD="#2a0b52", CARD_H="#3d1275", LINE="#5a1a8f",
        SNOW="#fbe9ff", MUTED="#b78ad6", ACCENT="#ffd23f", BLUE="#2de2e6", GREEN="#d4379f",
        GREEN_H="#f05bb8", RED="#e8503a", RED_H="#ff6f55", OFF="#3a1466", LIVE="#7affc8",
        LOGFG="#e6c6f7", SEL="#6a2aa8", ERR="#ff9a8a")),
    "Океан": dict(scene="ocean", light=False, sub="Глубокий анализ", tcol="#e6f6ff", scol="#ffd166", pal=_pal(
        BG="#06182a", PANEL="#0a2540", CARD="#103558", CARD_H="#184870", LINE="#1d5a88",
        SNOW="#e6f6ff", MUTED="#7fa8c8", ACCENT="#ffd166", BLUE="#4cc9f0", GREEN="#1c9c8c",
        GREEN_H="#27b8a6", RED="#e8505b", RED_H="#ff6b75", OFF="#1a4466", LIVE="#7cf7e0",
        LOGFG="#bfe3f8", SEL="#1f5f94", ERR="#ff9aa2")),
    "Сакура": dict(scene="sakura", light=True, sub="Тихий ход под цветущей сакурой", tcol="#4a2535", scol="#c2477a", pal=_pal(
        BG="#fff4f8", PANEL="#fbe6ee", CARD="#f6d6e2", CARD_H="#efc3d4", LINE="#e3a9bf",
        SNOW="#4a2535", MUTED="#a2778a", ACCENT="#c2477a", BLUE="#6a5acd", GREEN="#4aa37c",
        GREEN_H="#5bb98f", RED="#d6455d", RED_H="#e8607a", OFF="#e3c3d0", LIVE="#2fb37a",
        LOGFG="#5c3446", SEL="#f3b8cd", ERR="#c62828")),
    "Светлячки": dict(scene="forest", light=False, sub="Ночная партия в лесу", tcol="#e8f5e1", scol="#e6e36a", pal=_pal(
        BG="#07120d", PANEL="#0c1d15", CARD="#16352a", CARD_H="#1f4a3a", LINE="#27594a",
        SNOW="#e8f5e1", MUTED="#84a894", ACCENT="#e6e36a", BLUE="#7fd1c7", GREEN="#3f9d54",
        GREEN_H="#52b868", RED="#c9533f", RED_H="#e06a54", OFF="#24463a", LIVE="#b6f36b",
        LOGFG="#b9d9c3", SEL="#2f6b55", ERR="#ff9a85")),
    "Шахматы": dict(scene="chess", light=False, sub="Stockfish · Maia · chess.com / lichess", tcol="#f3ead7", scol="#c9a227", pal=_pal(
        BG="#150f0a", PANEL="#1d150e", CARD="#2b2016", CARD_H="#3a2c1e", LINE="#4a3827",
        SNOW="#f3ead7", MUTED="#a39888", ACCENT="#c9a227", BLUE="#7fb5d6", GREEN="#4f8f4a",
        GREEN_H="#62a85c", RED="#a8402f", RED_H="#c4553f", OFF="#40301f", LIVE="#8fd37a",
        LOGFG="#e8dcc4", SEL="#5c4a22", ERR="#ff9a85")),
}
THEMES.update({
    "Закат": dict(scene="gen", light=False, sub="Последняя партия перед закатом", tcol="#fff0e0", scol="#ffb454",
                  gen=make_gen("Звёзды", ["#1b1035", "#7a2a5a", "#f08a4b"], "#ffffff", 22,
                               orb=(0.74, 92, 32, "#ffd27a"), hills="#24102e"),
                  pal=auto_pal("#1a0f2a", "#ffeede", "#ffb454", "#7ec8ff", "#d4608a")),
    "Огонь": dict(scene="gen", light=False, sub="Горячая позиция", tcol="#ffe9d6", scol="#ff9a3c",
                  gen=make_gen("Искры", ["#140200", "#4a0e02", "#b03a08"], "#ffa347", 46, hills="#0d0200"),
                  pal=auto_pal("#150804", "#ffe9d6", "#ff9a3c", "#ffc08a", "#d2561a", red="#b3202a")),
    "Дождь": dict(scene="gen", light=False, sub="Дождливый вечер, тихий ход", tcol="#e3eefa", scol="#7fc4ff",
                  gen=make_gen("Дождь", ["#0b121c", "#1c2a3a", "#31485d"], "#9bbbd8", 55, flash=True),
                  pal=auto_pal("#0d1621", "#dbe7f3", "#7fc4ff", "#a6b8ff", "#3f7fb8")),
    "Сияние": dict(scene="gen", light=False, sub="Северное сияние над доской", tcol="#e3f6ff", scol="#5df0b8",
                   gen=make_gen("Сияние", ["#02060f", "#06182a", "#0b2a3a"], "#27e3a0", 50, hills="#02060d"),
                   pal=auto_pal("#050e18", "#e3f6ff", "#5df0b8", "#6cb8ff", "#1fa57a")),
    "Осень": dict(scene="gen", light=False, sub="Листопад и золотые ходы", tcol="#fbead2", scol="#f2a93b",
                  gen=make_gen("Листья", ["#2a1408", "#5a2a10", "#b3611f"], "#e0782a", 34, hills="#1a0c05"),
                  pal=auto_pal("#1f1209", "#fbead2", "#f2a93b", "#6fc2b0", "#c26a1a")),
    "Пустыня": dict(scene="gen", light=False, sub="Песчаный гамбит", tcol="#fbeccc", scol="#f2b35a",
                    gen=make_gen("Песок", ["#2a1a0a", "#8a4a1a", "#f2b35a"], "#f0d49a", 44,
                                 orb=(0.2, 88, 30, "#fff1b0"), hills="#5a3012"),
                    pal=auto_pal("#24160a", "#fbeccc", "#f2b35a", "#7fc0c0", "#b5651d")),
    "Киберпанк": dict(scene="gen", light=False, sub="Неоновый город, цифровые ходы", tcol="#e8f7ff", scol="#00f0ff",
                      gen=make_gen("Дождь", ["#0a0a14", "#1a0b2e", "#0f2a3a"], "#00f0ff", 34,
                                   fxover=dict(vx=(0, 0), vy=(2.5, 6), cols=["#00f0ff", "#ff3ea5", "#7a5cff"])),
                      pal=auto_pal("#0b0a14", "#e8f7ff", "#00f0ff", "#ff6bd6", "#8a2be2")),
    "Лаванда": dict(scene="gen", light=True, sub="Светлая и спокойная", tcol="#3a2a60", scol="#7a4fd6",
                    gen=make_gen("Лепестки", ["#f6f0ff", "#e0d2ff"], "#b79cf0", 24),
                    pal=auto_pal("#f6f1ff", "#2c2145", "#7a4fd6", "#3f7ad6", "#5b8f6a")),
    "Мята": dict(scene="gen", light=True, sub="Свежий ход", tcol="#173a2e", scol="#14916b",
                 gen=make_gen("Пузыри", ["#effcf6", "#c9f0de"], "#5fcfa4", 20),
                 pal=auto_pal("#f0fbf6", "#173a2e", "#14916b", "#2f7fb5", "#2faa7c")),
    "Бумага": dict(scene="gen", light=True, sub="Минимализм", tcol="#2d2a24", scol="#a8621c",
                   gen=make_gen("Нет", ["#f7f3ea", "#ebe3d0"], "#000000", 0),
                   pal=auto_pal("#f7f3ea", "#2d2a24", "#a8621c", "#3a6ea5", "#5a8a4a")),
    "Графит": dict(scene="gen", light=False, sub="Минимализм", tcol="#e6e8eb", scol="#4cc2ff",
                   gen=make_gen("Нет", ["#15171a", "#242a31"], "#ffffff", 0),
                   pal=auto_pal("#121417", "#e6e8eb", "#4cc2ff", "#8ab4ff", "#2e9e6a")),
})


def build_custom_theme() -> dict:
    """Тема «Своя» из CONFIG['custom_theme'] (редактор темы в настройках)."""
    raw = CONFIG.get("custom_theme")
    ct = dict(CUSTOM_DEFAULT)
    if isinstance(raw, dict):
        for k in CUSTOM_DEFAULT:
            if k in raw:
                ct[k] = raw[k]
    for k in CUSTOM_COLOR_KEYS:
        if not _hex_ok(str(ct[k])):
            ct[k] = CUSTOM_DEFAULT[k]
    if ct["fx"] not in FX_PRESETS:
        ct["fx"] = "Нет"
    try:
        n = max(0, min(200, int(float(ct["fxn"]))))
    except (TypeError, ValueError):
        n = 40
    r, g, b = _hex_rgb(ct["bg"])
    return dict(
        scene="gen", light=(0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.55, sub=str(ct["sub"]),
        tcol=ct["title"], scol=ct["accent"],
        gen=make_gen(ct["fx"], [ct["g1"], ct["g2"]], ct["fxcol"], n),
        pal=auto_pal(ct["bg"], ct["snow"], ct["accent"], ct["blue"], ct["green"], red=ct["red"]))


THEMES["Своя"] = build_custom_theme()
DEFAULT_THEME = "Новый год"

RC_DARK = {
    "brilliant": "#26c6da", "best": "#66bb6a", "excellent": "#9ccc65",
    "good": "#9aa9b8", "inaccuracy": "#f2c14e", "mistake": "#ff9a5a", "blunder": "#ff5252",
}
RC_LIGHT = {
    "brilliant": "#0a8f9c", "best": "#2d8a34", "excellent": "#4c9a2a",
    "good": "#666666", "inaccuracy": "#b8860b", "mistake": "#d2691e", "blunder": "#c62828",
}


def make_palette(name: str) -> dict:
    d = dict(THEMES[name]["pal"])
    d["ACCENT_H"] = _lerp(d["ACCENT"], "#ffffff", 0.3)
    return d


def run_gui() -> None:
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import filedialog, scrolledtext, ttk

    load_settings()
    if CONFIG.get("theme") not in THEMES:
        CONFIG["theme"] = DEFAULT_THEME

    # Текущая палитра. Меняется при смене темы, все виджеты берут цвета отсюда.
    P: dict[str, str] = make_palette(str(CONFIG["theme"]))

    def C(x: str) -> str:
        """Ключ палитры -> цвет; обычный hex возвращается как есть."""
        return P.get(x, x)

    # Алиасы нужны только для сборки главного окна при старте;
    # всё, что создаётся позже, берёт цвета из P.
    BG, PANEL, CARD, LINE = P["BG"], P["PANEL"], P["CARD"], P["LINE"]
    SNOW, MUTED, GOLD, BLUE = P["SNOW"], P["MUTED"], P["ACCENT"], P["BLUE"]
    GREEN, RED = P["GREEN"], P["RED"]

    root = tk.Tk()
    root.title("Chess Assistant")
    root.configure(bg=BG)
    root.minsize(780, 540)

    # ------------------------------------------------------------- ttk-стили
    sty = ttk.Style(root)
    try:
        sty.theme_use("clam")
    except Exception:
        pass

    def apply_styles() -> None:
        sty.configure(".", background=P["BG"], foreground=P["SNOW"], font=("Segoe UI", 10))
        sty.configure("TFrame", background=P["BG"])
        sty.configure("TLabel", background=P["BG"], foreground=P["SNOW"])
        sty.configure("Value.TLabel", font=("Segoe UI", 13, "bold"), foreground=P["ACCENT"])
        sty.configure("TEntry", fieldbackground=P["CARD"], foreground=P["SNOW"], insertcolor=P["SNOW"],
                      bordercolor=P["LINE"], lightcolor=P["CARD"], darkcolor=P["CARD"], padding=5)
        sty.configure("TCombobox", fieldbackground=P["CARD"], foreground=P["SNOW"], background=P["CARD"],
                      arrowcolor=P["ACCENT"], bordercolor=P["LINE"], lightcolor=P["CARD"],
                      darkcolor=P["CARD"], padding=5)
        sty.map("TCombobox",
                fieldbackground=[("readonly", P["CARD"])], foreground=[("readonly", P["SNOW"])],
                selectbackground=[("readonly", P["CARD"])], selectforeground=[("readonly", P["SNOW"])],
                background=[("active", P["CARD"])])
        sty.configure("Treeview", background=P["CARD"], fieldbackground=P["CARD"],
                      foreground=P["SNOW"], rowheight=24, borderwidth=0)
        sty.configure("Treeview.Heading", background=P["PANEL"], foreground=P["ACCENT"], relief="flat",
                      font=("Segoe UI", 9, "bold"))
        sty.map("Treeview", background=[("selected", P["SEL"])], foreground=[("selected", P["SNOW"])])
        sty.configure("Vertical.TScrollbar", background=P["CARD"], troughcolor=P["PANEL"],
                      bordercolor=P["PANEL"], arrowcolor=P["MUTED"])
        root.option_add("*TCombobox*Listbox.background", P["CARD"])
        root.option_add("*TCombobox*Listbox.foreground", P["SNOW"])
        root.option_add("*TCombobox*Listbox.selectBackground", P["SEL"])
        root.option_add("*TCombobox*Listbox.selectForeground", P["SNOW"])
        root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 10))

    apply_styles()

    # --------------------------------------------------------- свои виджеты
    btn_reg: list = []
    tog_reg: list = []

    class Btn(tk.Label):
        """Плоская кнопка с плавной подсветкой при наведении."""

        def __init__(self, master, text, command, bg="CARD", hover="CARD_H", fg="SNOW",
                     padx=20, pady=9, bold=True):
            super().__init__(master, text=text, bg=C(bg), fg=C(fg), padx=padx, pady=pady,
                             font=("Segoe UI", 10, "bold" if bold else "normal"), cursor="hand2")
            self.bk, self.hk, self.fk, self.cmd = bg, hover, fg, command
            self.enabled = True
            self._t = 0.0
            self._target = 0.0
            self._job = None
            self.bind("<Enter>", lambda e: self._go(1.0))
            self.bind("<Leave>", lambda e: self._go(0.0))
            self.bind("<Button-1>", self._click)
            btn_reg.append(self)

        def _click(self, _e=None):
            if self.enabled and self.cmd:
                self.cmd()

        def _go(self, target: float) -> None:
            self._target = target if self.enabled else 0.0
            if self._job is None:
                self._step()

        def _base(self) -> str:
            return C(self.bk) if self.enabled else _lerp(P["BG"], P["CARD"], 0.55)

        def _step(self) -> None:
            try:
                d = self._target - self._t
                if abs(d) < 0.05:
                    self._t = self._target
                    self._job = None
                else:
                    self._t += d * 0.35
                    self._job = self.after(16, self._step)
                if self.enabled:
                    self.config(bg=_lerp(self._base(), C(self.hk), self._t))
                else:
                    self.config(bg=self._base())
            except tk.TclError:
                self._job = None

        def set_enabled(self, on: bool) -> None:
            self.enabled = on
            self._target = 0.0
            self._t = 0.0
            self.refresh()

        def refresh(self) -> None:
            self.config(fg=C(self.fk) if self.enabled else _lerp(P["MUTED"], P["BG"], 0.45),
                        cursor="hand2" if self.enabled else "arrow")
            self._step()

        def restyle(self, text: str, bg: str, hover: str) -> None:
            self.bk, self.hk = bg, hover
            self.config(text=text)
            self._step()

    class Toggle(tk.Canvas):
        """Переключатель с анимацией ползунка, привязан к BooleanVar."""

        def __init__(self, master, var, text, bg=None):
            self._font = tkfont.Font(family="Segoe UI", size=10)
            super().__init__(master, width=52 + self._font.measure(text) + 4, height=26,
                             bg=bg or P["BG"], highlightthickness=0, cursor="hand2")
            self.var = var
            self.pos = 1.0 if var.get() else 0.0
            self._job = None
            self._txt = self.create_text(52, 13, text=text, anchor="w", fill=P["SNOW"], font=self._font)
            self._draw()
            self.bind("<Button-1>", lambda e: var.set(not var.get()))
            self._tid = var.trace_add("write", lambda *a: self._anim())
            self.bind("<Destroy>", self._destroyed)
            tog_reg.append(self)

        def _destroyed(self, _e=None) -> None:
            try:
                self.var.trace_remove("write", self._tid)
            except Exception:
                pass

        def refresh(self) -> None:
            self.itemconfig(self._txt, fill=P["SNOW"])
            self._draw()

        def _draw(self) -> None:
            self.delete("sw")
            col = _lerp(P["OFF"], P["GREEN"], self.pos)
            self.create_oval(2, 3, 22, 23, fill=col, outline="", tags="sw")
            self.create_oval(22, 3, 42, 23, fill=col, outline="", tags="sw")
            self.create_rectangle(12, 3, 32, 23, fill=col, outline="", tags="sw")
            cx = 12 + self.pos * 20
            knob = "#ffffff" if not THEMES[str(CONFIG["theme"])]["light"] else "#fffafc"
            self.create_oval(cx - 8, 5, cx + 8, 21, fill=knob, outline="", tags="sw")

        def _anim(self) -> None:
            if self._job is None:
                self._tick()

        def _tick(self) -> None:
            try:
                target = 1.0 if self.var.get() else 0.0
                d = target - self.pos
                if abs(d) < 0.05:
                    self.pos = target
                    self._job = None
                else:
                    self.pos += d * 0.4
                    self._job = self.after(16, self._tick)
                self._draw()
            except tk.TclError:
                self._job = None

    def combo(parent, var, values, width=20) -> ttk.Combobox:
        cb = ttk.Combobox(parent, textvariable=var, values=values, state="readonly",
                          width=width, font=("Segoe UI", 10))
        cb.bind("<<ComboboxSelected>>", lambda e: e.widget.selection_clear(), add="+")
        return cb

    def cap(parent, text: str) -> tk.Label:
        return tk.Label(parent, text=text.upper(), bg=P["BG"], fg=P["MUTED"], font=("Segoe UI", 8, "bold"))

    # ------------------------------------------------ анимированная шапка (темы)
    HH = 132
    hdr = tk.Canvas(root, height=HH, width=700, bg=BG, highlightthickness=0)
    hdr.pack(fill="x")
    scene_state: dict = {"ns": {}, "tick": None}

    def star_pts(cx: float, cy: float, r: float) -> list[float]:
        pts: list[float] = []
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            rr = r if i % 2 == 0 else r * 0.45
            pts += [cx + rr * math.cos(ang), cy + rr * math.sin(ang)]
        return pts

    def holiday_text() -> str:
        today = datetime.date.today()
        if today.month == 1 and today.day <= 14:
            return f"С Новым годом, {today.year}!"
        if today.month == 12 and today.day == 31:
            return "Новый год уже сегодня!"
        ny = datetime.date(today.year + 1, 1, 1)
        n = (ny - today).days
        return f"До {ny.year} года — {n} {_days_word(n)}"

    def grad(W: int, stops: list[str], y0: float = 0, y1: float = HH, steps: int = 24) -> None:
        for i in range(steps):
            f = i / (steps - 1) * (len(stops) - 1)
            k = min(int(f), len(stops) - 2)
            col = _lerp(stops[k], stops[k + 1], f - k)
            hdr.create_rectangle(0, y0 + i * (y1 - y0) / steps, W, y0 + (i + 1) * (y1 - y0) / steps + 1,
                                 fill=col, outline="")

    MARKS = {
        "Новый год": "❄", "Космос": "✦", "Матрица": "▣", "Синтвейв": "◈",
        "Океан": "≈", "Сакура": "❀", "Светлячки": "✧", "Шахматы": "♞",
        "Закат": "✶", "Огонь": "▲", "Дождь": "⋮", "Сияние": "✺",
        "Осень": "❦", "Пустыня": "○", "Киберпанк": "⌁", "Лаванда": "❀",
        "Мята": "○", "Бумага": "—", "Графит": "·", "Своя": "✦",
    }

    def head_text() -> None:
        th = THEMES[str(CONFIG["theme"])]
        name = str(CONFIG["theme"])
        sub = "С праздниками" if th["scene"] == "newyear" else th["sub"]
        mark = MARKS.get(name, "")
        line = f"{mark}   {sub}" if mark and sub else (sub or mark)
        hdr.create_text(24, 56, text="♞  Chess Assistant", anchor="w", fill=th["tcol"],
                        font=("Segoe UI", 21, "bold"))
        hdr.create_text(26, 88, text=line, anchor="w", fill=th["scol"], font=("Segoe UI", 11))

    def _bank(W: int, gh: float, ph: float, t: float) -> list[float]:
        pts = [0, HH]
        for x in range(0, W + 14, 8):
            y = HH - gh - 3.4 * math.sin(x / 50 + ph + t * 0.16) - 1.5 * math.sin(x / 18 - t * 0.25)
            pts += [x, y]
        pts += [W, HH]
        return pts

    def lay_atmo(W: int, ns: dict, spec: dict | None) -> None:
        """Мелкие частицы, мягкий край снизу и шарик — снег с картинки, в цветах темы."""
        if not spec or not spec.get("n"):
            ns["atmo"] = None
            return
        ns["atmo"] = spec
        gh = float(spec.get("gh", 12))
        ns["agph"] = random.random() * 6.28
        ns["agh"] = gh
        if spec.get("ground"):
            ns["agnd"] = hdr.create_polygon(_bank(W, gh, ns["agph"], 0.0), fill=spec["ground"], outline="")
        else:
            ns["agnd"] = None
        if spec.get("ball"):
            ball = spec["ball"]
            bx = W * float(spec.get("bf", 0.72))
            br = float(spec.get("br", 7))
            by = HH - gh + 1
            hdr.create_oval(bx - br - 3, by - 2, bx + br + 3, by + 4,
                            fill=_lerp(ball, "#000000", 0.5), outline="")
            ns["aball"] = hdr.create_oval(bx - br, by - br * 2.05, bx + br, by, fill=ball, outline="")
            ns["abx"], ns["abr"] = bx, br
        else:
            ns["aball"] = None
        cols = list(spec.get("cols") or ["#ffffff"])
        lo, hi = spec.get("size", (0.45, 1.5))
        vlo, vhi = spec.get("vy", (0.15, 0.5))
        ns["amotes"] = []
        for _ in range(int(spec["n"])):
            r = random.uniform(lo, hi)
            x, y = random.uniform(0, max(W, 1)), random.uniform(0, HH)
            iid = hdr.create_oval(x - r, y - r, x + r, y + r, fill=random.choice(cols), outline="")
            ns["amotes"].append({"id": iid, "x": x, "y": y, "r": r,
                                 "v": random.uniform(vlo, vhi), "p": random.uniform(0, 6.28)})

    def tick_atmo(t: float, W: int, ns: dict) -> None:
        spec = ns.get("atmo")
        if not spec:
            return
        sway = float(spec.get("sway", 0.4))
        for m in ns.get("amotes") or []:
            m["y"] += m["v"]
            m["x"] += math.sin(t * 1.15 + m["p"]) * sway
            if m["v"] >= 0 and (m["y"] > HH - 3 or m["x"] < -10 or m["x"] > W + 10):
                m["y"] = random.uniform(-10, -1)
                m["x"] = random.uniform(0, max(W, 1))
            elif m["v"] < 0 and m["y"] < -8:
                m["y"] = HH - 4
                m["x"] = random.uniform(0, max(W, 1))
            r = m["r"]
            hdr.coords(m["id"], m["x"] - r, m["y"] - r, m["x"] + r, m["y"] + r)
        if ns.get("agnd") is not None:
            hdr.coords(ns["agnd"], *_bank(W, ns["agh"], ns.get("agph", 0.0), t))
        if ns.get("aball") is not None:
            br, bx = ns["abr"], ns["abx"]
            by = HH - ns["agh"] + 1 + math.sin(t * 1.25) * 0.6
            hdr.coords(ns["aball"], bx - br, by - br * 2.05, bx + br, by)

    def atmo_for(scene: str) -> dict | None:
        if scene == "gen":
            g = THEMES[str(CONFIG["theme"])].get("gen") or {}
            fx = g.get("fx") or {}
            cols = list(fx.get("cols") or [])
            if not cols:
                th = THEMES[str(CONFIG["theme"])]
                cols = [th.get("scol") or "#ffffff", th.get("tcol") or "#ffffff"]
            vy = fx.get("vy")
            rise = bool(vy and vy[1] < 0)
            return dict(
                n=20 if fx else 54,
                cols=cols[:3], size=(0.45, 1.45),
                vy=(-0.55, -0.16) if rise else (0.14, 0.5), sway=0.4,
                ground=None if g.get("hills") else _lerp(g["grad"][0], cols[0], 0.32),
                gh=13, ball=None if (g.get("orb") or g.get("hills")) else cols[0], bf=0.78, br=7,
            )
        table = {
            "space": dict(n=48, cols=["#ffffff", "#e4dcff", "#9ecbff"], size=(0.35, 1.25),
                          vy=(0.06, 0.22), sway=0.22, ground="#070414", gh=11, ball=None),
            "matrix": dict(n=36, cols=["#0d4d28", "#1f8f4a", "#7dffb0"], size=(0.45, 1.35),
                           vy=(0.4, 1.15), sway=0.1, ground="#010803", gh=12, ball="#5dff9a", bf=0.82, br=6),
            "synth": dict(n=32, cols=["#ff7bd0", "#2de2e6", "#ffd23f"], size=(0.5, 1.5),
                          vy=(0.18, 0.55), sway=0.28, ground="#140028", gh=14, ball="#ffd23f", bf=0.16, br=7),
            "ocean": dict(n=24, cols=["#e7f7ff", "#9fd8ef", "#ffffff"], size=(0.6, 1.7),
                          vy=(-0.65, -0.22), sway=0.22, ground=None, ball="#f4fcff", bf=0.3, br=6),
            "sakura": dict(n=22, cols=["#ffd0e0", "#fff6f9", "#ff9fbd"], size=(1.1, 2.2),
                           vy=(0.28, 0.7), sway=0.55, ground=None, ball="#ffb3cc", bf=0.18, br=7),
            "forest": dict(n=28, cols=["#f6f3a4", "#d6e86a", "#fffde0"], size=(0.4, 1.3),
                           vy=(0.05, 0.2), sway=0.45, ground=None, ball=None),
            "chess": dict(n=26, cols=["#f0d48a", "#e7d7b4", "#8d6a2f"], size=(0.4, 1.25),
                          vy=(0.12, 0.4), sway=0.18, ground=None, ball=None),
        }
        return table.get(scene)

    # ---- Новый год
    def build_newyear(W: int, ns: dict) -> None:
        grad(W, ["#070b12", "#121a2a", "#1a3354"], steps=22)
        r2 = random.Random(5)
        ns["stars"] = []
        for _ in range(26):
            x, y = r2.uniform(0, W), r2.uniform(26, HH - 30)
            sid = hdr.create_oval(x - 1, y - 1, x + 1, y + 1, fill="#2a4668", outline="")
            ns["stars"].append((sid, r2.uniform(0, 6.28)))
        cx = W - 80
        ns["cx"] = cx
        tiers = [(30, 62, 21, "#2a9d62"), (46, 86, 31, "#1f8a52"), (66, 110, 42, "#17753f")]
        hdr.create_rectangle(cx - 6, 106, cx + 6, HH - 6, fill="#5b3a24", outline="")
        for top, bot, hw, col in tiers:
            hdr.create_polygon(cx, top, cx + hw, bot, cx - hw, bot, fill=col, outline="#0f4a2b")
        palette = ["#e25a65", "#f2c14e", "#6cc4ff", "#ff8fd0", "#ffffff"]
        ro = random.Random(11)
        ns["orn"] = []
        for _ in range(15):
            top, bot, hw, _c = tiers[ro.randrange(3)]
            y = ro.uniform(top + 10, bot - 6)
            half = hw * (y - top) / (bot - top)
            x = cx + ro.uniform(-0.8, 0.8) * half
            col = ro.choice(palette)
            oid = hdr.create_oval(x - 2.6, y - 2.6, x + 2.6, y + 2.6, fill=col, outline="")
            ns["orn"].append((oid, ro.uniform(0, 6.28), col))
        ns["star"] = hdr.create_polygon(star_pts(cx, 26, 9), fill="#f2c14e", outline="#fff3c4")
        head_text()
        seg = 96
        wire: list[float] = []
        for x in range(-10, W + 14, 6):
            wire += [x, 6 + 13 * math.sin(math.pi * ((x % seg) / seg))]
        hdr.create_line(wire, smooth=True, fill="#3b6a50", width=2)
        colors = ["#e25a65", "#f2c14e", "#4fe0a0", "#6cc4ff"]
        ns["bulbs"] = []
        for i, x in enumerate(range(14, W, 28)):
            y = 6 + 13 * math.sin(math.pi * ((x % seg) / seg)) + 5
            col = colors[i % len(colors)]
            bid = hdr.create_oval(x - 4, y - 4, x + 4, y + 4, fill=col, outline="")
            ns["bulbs"].append((bid, i * 0.9, col))
        lay_atmo(W, ns, dict(
            n=120, cols=["#ffffff", "#f7fbff", "#d7e4f2"], size=(0.4, 1.55),
            vy=(0.08, 0.38), sway=0.7, ground="#f7f9fc", gh=20, ball="#ffffff", bf=0.46, br=8,
        ))

    def tick_newyear(t: float, W: int, ns: dict) -> None:
        for bid, ph, col in ns["bulbs"]:
            b = 0.3 + 0.7 * (0.5 + 0.5 * math.sin(t * 2.6 + ph))
            hdr.itemconfig(bid, fill=_lerp("#14202c", col, b))
        for oid, ph, col in ns["orn"]:
            b = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(t * 2.1 + ph))
            hdr.itemconfig(oid, fill=_lerp("#1a3a2a", col, b))
        for sid, ph in ns["stars"]:
            hdr.itemconfig(sid, fill=_lerp("#1f3a5c", "#ffffff", 0.5 + 0.5 * math.sin(t * 1.7 + ph)))
        hdr.coords(ns["star"], *star_pts(ns["cx"], 26, 8.5 + 1.6 * math.sin(t * 2.2)))
        tick_atmo(t, W, ns)

    # ---- Космос
    def build_space(W: int, ns: dict) -> None:
        grad(W, ["#05020f", "#140a33", "#2a1060"])
        rr = random.Random(3)
        ns["stars"] = []
        for _ in range(85):
            x, y, r = rr.uniform(0, W), rr.uniform(0, HH), rr.uniform(0.6, 1.8)
            sid = hdr.create_oval(x - r, y - r, x + r, y + r, fill="#2a2466", outline="")
            ns["stars"].append((sid, rr.uniform(0, 6.28), rr.uniform(0.8, 2.6)))
        px, py = W - 110, 64
        hdr.create_oval(px - 62, py - 14, px + 62, py + 14, outline="#5a3fa8", width=3, tags="planet")
        hdr.create_oval(px - 34, py - 34, px + 34, py + 34, fill="#7b4fd6", outline="", tags="planet")
        hdr.create_arc(px - 34, py - 34, px + 34, py + 34, start=200, extent=150, fill="#5636a8",
                       outline="", style="chord", tags="planet")
        hdr.create_oval(px - 22, py - 24, px - 6, py - 12, fill="#9a74f0", outline="", tags="planet")
        hdr.create_arc(px - 62, py - 14, px + 62, py + 14, start=180, extent=180, style="arc",
                       outline="#a98bff", width=3, tags="planet")
        ns["bob"] = 0.0
        ns["shoot"] = None
        head_text()

    def tick_space(t: float, W: int, ns: dict) -> None:
        for sid, ph, sp in ns["stars"]:
            hdr.itemconfig(sid, fill=_lerp("#2a2466", "#ffffff", 0.5 + 0.5 * math.sin(t * sp + ph)))
        dy = 3 * math.sin(t * 0.8)
        hdr.move("planet", 0, dy - ns["bob"])
        ns["bob"] = dy
        s = ns["shoot"]
        if s is None:
            if random.random() < 0.014:
                x, y = random.uniform(W * 0.3, W), random.uniform(0, 40)
                ns["shoot"] = {"id": hdr.create_line(x + 26, y - 10, x, y, fill="#ffffff", width=2),
                               "life": 40}
        else:
            hdr.move(s["id"], -8, 3.5)
            s["life"] -= 1
            hdr.itemconfig(s["id"], fill=_lerp("#2a2466", "#ffffff", s["life"] / 40))
            if s["life"] <= 0:
                hdr.delete(s["id"])
                ns["shoot"] = None
        tick_atmo(t, W, ns)

    # ---- Матрица
    MX_CHARS = "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄ0123456789"

    def build_matrix(W: int, ns: dict) -> None:
        grad(W, ["#000a03", "#02160a"])
        ns["cols"] = []
        for x in range(10, W, 18):
            n = random.randint(5, 9)
            y = random.uniform(-HH, HH)
            tid = hdr.create_text(x, y - 13, text="\n".join(random.choice(MX_CHARS) for _ in range(n)),
                                  anchor="s", fill="#0c7a38", font=("Consolas", 10))
            hid = hdr.create_text(x, y, text=random.choice(MX_CHARS), anchor="s",
                                  fill="#c8ffd9", font=("Consolas", 10, "bold"))
            ns["cols"].append({"x": x, "y": y, "n": n, "v": random.uniform(1.5, 4.5), "tid": tid, "hid": hid})
        hdr.create_rectangle(14, 34, 380, 102, fill="#000a03", outline="", stipple="gray50")
        head_text()

    def tick_matrix(t: float, W: int, ns: dict) -> None:
        for c in ns["cols"]:
            c["y"] += c["v"]
            if c["y"] - c["n"] * 13 > HH:
                c["y"] = random.uniform(-30, 10)
                c["v"] = random.uniform(1.5, 4.5)
            hdr.coords(c["tid"], c["x"], c["y"] - 13)
            hdr.coords(c["hid"], c["x"], c["y"])
        for c in random.sample(ns["cols"], min(8, len(ns["cols"]))):
            hdr.itemconfig(c["tid"], text="\n".join(random.choice(MX_CHARS) for _ in range(c["n"])))
            hdr.itemconfig(c["hid"], text=random.choice(MX_CHARS))
        tick_atmo(t, W, ns)

    # ---- Синтвейв
    def build_synth(W: int, ns: dict) -> None:
        hz = 98
        grad(W, ["#10002b", "#5a0f8a", "#ff3ea5"], 0, hz, 20)
        hdr.create_rectangle(0, hz, W, HH, fill="#12002e", outline="")
        cx, r = min(W * 0.72, W - 120), 42
        for y in range(int(hz - r), hz):
            rel = (y - (hz - r)) / r
            if rel > 0.42 and (y % 7) < 1 + int(rel * 4):
                continue
            hw = math.sqrt(max(0.0, r * r - (y - hz) ** 2))
            hdr.create_rectangle(cx - hw, y, cx + hw, y + 2, fill=_lerp("#ffe14d", "#ff3ea5", rel), outline="")
        for i in range(-13, 14):
            hdr.create_line(W / 2 + i * 7, hz, W / 2 + i * W / 15, HH, fill="#b02a98")
        ns["hl"] = [hdr.create_line(0, hz, W, hz, fill="#ff7bd0", width=1) for _ in range(6)]
        hdr.create_line(0, hz, W, hz, fill="#ff9be0", width=2)
        ns["hz"] = hz
        head_text()

    def tick_synth(t: float, W: int, ns: dict) -> None:
        hz = ns["hz"]
        n = len(ns["hl"])
        for k, lid in enumerate(ns["hl"]):
            s = (t * 0.45 + k / n) % 1.0
            y = hz + (HH - hz) * s * s
            hdr.coords(lid, 0, y, W, y)
            hdr.itemconfig(lid, fill=_lerp("#5a1a8f", "#ff7bd0", s))
        tick_atmo(t, W, ns)

    # ---- Океан
    def build_ocean(W: int, ns: dict) -> None:
        grad(W, ["#02203d", "#0a5a8f", "#1a86b8"])
        for x in range(30, W, 140):
            hdr.create_polygon(x, 0, x + 34, 0, x + 110, HH, x + 50, HH, fill="#9fe0ff", outline="",
                               stipple="gray12")
        ns["bub"] = []
        for _ in range(16):
            r = random.uniform(2, 5)
            x, y = random.uniform(0, W), random.uniform(0, HH)
            bid = hdr.create_oval(x - r, y - r, x + r, y + r, outline="#bfeaff", fill="")
            ns["bub"].append({"id": bid, "x": x, "y": y, "r": r, "v": random.uniform(0.4, 1.1),
                              "p": random.uniform(0, 6.28)})
        fx, fy = -60.0, 66.0
        ns["fx"] = fx
        hdr.create_oval(fx - 14, fy - 6, fx + 14, fy + 6, fill="#1f78a8", outline="", tags="fish")
        hdr.create_polygon(fx - 12, fy, fx - 24, fy - 8, fx - 24, fy + 8, fill="#1f78a8", outline="", tags="fish")
        hdr.create_oval(fx + 6, fy - 3, fx + 9, fy, fill="#9fe0ff", outline="", tags="fish")
        head_text()
        ns["wv"] = []
        for k, (col, base) in enumerate((("#0e6ba3", 108), ("#0c5a8c", 116), ("#0a4a75", 124))):
            ns["wv"].append((hdr.create_polygon(0, HH, W, HH, fill=col, outline=""), base, k))

    def tick_ocean(t: float, W: int, ns: dict) -> None:
        for b in ns["bub"]:
            b["y"] -= b["v"]
            b["x"] += math.sin(t * 2 + b["p"]) * 0.3
            if b["y"] < -6:
                b["y"] = HH + 4
                b["x"] = random.uniform(0, W)
            r_ = b["r"]
            hdr.coords(b["id"], b["x"] - r_, b["y"] - r_, b["x"] + r_, b["y"] + r_)
        dx = 0.9
        hdr.move("fish", dx, math.sin(t * 2) * 0.25)
        ns["fx"] += dx
        if ns["fx"] > W + 40:
            hdr.move("fish", -(W + 110), 0)
            ns["fx"] -= W + 110
        for pid, base, k in ns["wv"]:
            pts: list[float] = []
            for x in range(0, W + 9, 8):
                pts += [x, base + 4 * math.sin(x / (38 + 9 * k) + t * (1.1 + 0.4 * k) + k)]
            pts += [W, HH, 0, HH]
            hdr.coords(pid, *pts)
        tick_atmo(t, W, ns)

    # ---- Сакура (светлая)
    def build_sakura(W: int, ns: dict) -> None:
        grad(W, ["#fff4f8", "#ffdbe8"])
        hdr.create_oval(W * 0.55 - 40, 6, W * 0.55 + 40, 86, fill="#fff9fb", outline="")
        br = [W + 10, 8, W - 90, 24, W - 190, 20, W - 300, 44]
        hdr.create_line(br, smooth=True, fill="#7a4a3a", width=5)
        hdr.create_line(W - 190, 20, W - 215, 62, W - 205, 86, smooth=True, fill="#7a4a3a", width=3)
        hdr.create_line(W - 100, 24, W - 80, 66, smooth=True, fill="#7a4a3a", width=3)
        rr = random.Random(9)
        spots = [(W - 20, 12), (W - 70, 20), (W - 120, 24), (W - 160, 22), (W - 205, 24),
                 (W - 260, 36), (W - 295, 44), (W - 214, 60), (W - 206, 84), (W - 82, 64), (W - 92, 40)]
        ns["blos"] = []
        for x, y in spots:
            for _ in range(2):
                bx, by, r = x + rr.uniform(-9, 9), y + rr.uniform(-8, 8), rr.uniform(4.5, 7)
                oid = hdr.create_oval(bx - r, by - r, bx + r, by + r, fill="#ffb3cc", outline="#ff93b6")
                ns["blos"].append((oid, rr.uniform(0, 6.28)))
        pts = [0, HH]
        for x in range(0, W + 11, 10):
            pts += [x, HH - 8 + 3 * math.sin(x / 40.0)]
        pts += [W, HH]
        hdr.create_polygon(pts, fill="#ffc7da", outline="")
        head_text()
        ns["pet"] = []
        for _ in range(30):
            r = random.uniform(2.2, 4.2)
            x, y = random.uniform(0, W), random.uniform(0, HH)
            pid = hdr.create_oval(x - r * 1.4, y - r, x + r * 1.4, y + r,
                                  fill=random.choice(["#ff9fbd", "#ffc2d6", "#ff86ab"]), outline="")
            ns["pet"].append({"id": pid, "x": x, "y": y, "r": r, "v": 0.5 + r * 0.22,
                              "p": random.uniform(0, 6.28)})

    def tick_sakura(t: float, W: int, ns: dict) -> None:
        for p in ns["pet"]:
            p["y"] += p["v"]
            p["x"] += math.sin(t * 1.6 + p["p"]) * 0.7 + 0.25
            if p["y"] > HH - 4 or p["x"] > W + 8:
                p["y"] = -6.0
                p["x"] = random.uniform(-20, W)
            r_ = p["r"]
            hdr.coords(p["id"], p["x"] - r_ * 1.4, p["y"] - r_, p["x"] + r_ * 1.4, p["y"] + r_)
        for oid, ph in ns["blos"]:
            hdr.itemconfig(oid, fill=_lerp("#ffa6c3", "#ffd0e0", 0.5 + 0.5 * math.sin(t * 1.2 + ph)))
        tick_atmo(t, W, ns)

    # ---- Светлячки
    def build_forest(W: int, ns: dict) -> None:
        grad(W, ["#020a0a", "#0a2016", "#12372a"])
        mx, my = W - 100, 38
        hdr.create_oval(mx - 46, my - 46, mx + 46, my + 46, fill="#102b21", outline="")
        hdr.create_oval(mx - 32, my - 32, mx + 32, my + 32, fill="#1b4838", outline="")
        hdr.create_oval(mx - 20, my - 20, mx + 20, my + 20, fill="#f3f7d0", outline="")
        rr = random.Random(4)
        for layer, (col, lo, hi) in enumerate((("#071a13", 24, 44), ("#04100c", 18, 34))):
            for x in range(-10 + layer * 17, W + 20, 34):
                h = rr.uniform(lo, hi) if x < 420 else rr.uniform(lo + 6, hi + 30)
                hdr.create_polygon(x, HH, x + 17, HH - h, x + 34, HH, fill=col, outline="")
                hdr.create_polygon(x + 4, HH - h * 0.45, x + 17, HH - h * 1.12, x + 30, HH - h * 0.45,
                                   fill=col, outline="")
        head_text()
        ns["ff"] = []
        for _ in range(26):
            bx, by = random.uniform(0, W), random.uniform(28, HH - 12)
            g = hdr.create_oval(bx - 6, by - 6, bx + 6, by + 6, fill="#12372a", outline="")
            c = hdr.create_oval(bx - 2, by - 2, bx + 2, by + 2, fill="#f5f26a", outline="")
            ns["ff"].append({"g": g, "c": c, "bx": bx, "by": by, "ph": random.uniform(0, 6.28),
                             "sx": random.uniform(0.3, 0.9), "sy": random.uniform(0.4, 1.1)})

    def tick_forest(t: float, W: int, ns: dict) -> None:
        for f in ns["ff"]:
            x = f["bx"] + 14 * math.sin(t * f["sx"] + f["ph"])
            y = f["by"] + 8 * math.sin(t * f["sy"] + f["ph"] * 1.7)
            b = 0.5 + 0.5 * math.sin(t * 2.2 + f["ph"] * 3)
            hdr.coords(f["g"], x - 7, y - 7, x + 7, y + 7)
            hdr.coords(f["c"], x - 2, y - 2, x + 2, y + 2)
            hdr.itemconfig(f["g"], fill=_lerp("#12372a", "#a3a83a", b * 0.8))
            hdr.itemconfig(f["c"], fill=_lerp("#4a6a2a", "#fbf88a", b))
        tick_atmo(t, W, ns)

    # ---- Шахматы
    SQ = 22

    def build_chess(W: int, ns: dict) -> None:
        hdr.create_rectangle(0, 0, W, HH, fill="#1a120b", outline="")
        for r in range(HH // SQ + 1):
            for c in range(-2, W // SQ + 4):
                if (r + c) % 2 == 0:
                    hdr.create_rectangle(c * SQ, r * SQ, c * SQ + SQ, r * SQ + SQ, fill="#241910",
                                         outline="", tags="sq")
        ns["off"] = 0.0
        rr = random.Random(6)
        ns["gl"] = []
        for i, ch in enumerate("♜♝♛♚♝♟♜"):
            x = W * 0.38 + i * (W * 0.62 / 7) + rr.uniform(-8, 8)
            y = rr.uniform(34, 100)
            gid = hdr.create_text(x, y, text=ch, fill="#3a2a1b", font=("Segoe UI Symbol", 26))
            ns["gl"].append((gid, x, y, rr.uniform(0, 6.28)))
        head_text()
        x0 = W - 230
        ns["x0"] = x0
        ns["kn"] = {"gx": 3, "gy": 1, "sx": 0.0, "sy": 0.0, "ex": 0.0, "ey": 0.0, "p": 1.0, "pause": 0.4}
        kx, ky = x0 + 3 * 30, 50 + 1 * 26
        ns["kn"].update(sx=kx, sy=ky, ex=kx, ey=ky)
        ns["kid"] = hdr.create_text(kx, ky, text="♞", fill="#e0b95a", font=("Segoe UI Symbol", 34))
        ns["kt"] = 0.0

    def tick_chess(t: float, W: int, ns: dict) -> None:
        step = 0.5
        hdr.move("sq", -step, 0)
        ns["off"] += step
        if ns["off"] >= 2 * SQ:
            hdr.move("sq", 2 * SQ, 0)
            ns["off"] -= 2 * SQ
        for gid, x, y, ph in ns["gl"]:
            hdr.coords(gid, x, y + 4 * math.sin(t * 0.9 + ph))
        k = ns["kn"]
        dt = min(0.1, max(0.0, t - ns["kt"]))
        ns["kt"] = t
        if k["p"] < 1.0:
            k["p"] = min(1.0, k["p"] + dt / 0.8)
            e = k["p"] * k["p"] * (3 - 2 * k["p"])
            x = k["sx"] + (k["ex"] - k["sx"]) * e
            y = k["sy"] + (k["ey"] - k["sy"]) * e - math.sin(math.pi * k["p"]) * 20
            hdr.coords(ns["kid"], x, y)
            if k["p"] >= 1.0:
                k["pause"] = 0.55
        else:
            k["pause"] -= dt
            if k["pause"] <= 0:
                moves = [(a, b) for a, b in ((1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1))
                         if 0 <= k["gx"] + a <= 6 and 0 <= k["gy"] + b <= 2]
                a, b = random.choice(moves)
                k["gx"] += a
                k["gy"] += b
                k["sx"], k["sy"] = k["ex"], k["ey"]
                k["ex"], k["ey"] = ns["x0"] + k["gx"] * 30, 50 + k["gy"] * 26
                k["p"] = 0.0
        tick_atmo(t, W, ns)

    # ---- Универсальная сцена (новые темы и «Своя»)
    def build_gen(W: int, ns: dict) -> None:
        g = THEMES[str(CONFIG["theme"])]["gen"]
        ns["g"] = g
        grad(W, g["grad"])
        rr = random.Random(7)
        ns["sbase"] = g["grad"][0]
        ns["stars"] = []
        for _ in range(int(g.get("stars", 0))):
            x, y, r = rr.uniform(0, W), rr.uniform(0, HH - 20), rr.uniform(0.6, 1.7)
            sid = hdr.create_oval(x - r, y - r, x + r, y + r, fill=ns["sbase"], outline="")
            ns["stars"].append((sid, rr.uniform(0, 6.28), rr.uniform(0.8, 2.6)))
        ns["aur"] = []
        for k, col in enumerate(g.get("aurora", [])):
            pid = hdr.create_polygon(0, 0, 0, 0, 0, 0, fill=_lerp(g["grad"][1], col, 0.42), outline="")
            ns["aur"].append((pid, 34 + k * 12, 14 + k * 4, 70 + k * 25, 0.5 + 0.2 * k, 26 + k * 6))
        ns["orb"] = None
        orb = g.get("orb")
        if orb:
            ox, oy, orad, ocol = orb
            mid = g["grad"][len(g["grad"]) // 2]
            ids = [(hdr.create_oval(0, 0, 1, 1, fill=_lerp(mid, ocol, mix), outline=""), sc)
                   for sc, mix in ((2.0, .18), (1.45, .4), (1.0, 1.0))]
            ns["orb"] = (ids, W * ox, oy, orad)
        if g.get("hills"):
            rh = random.Random(3)
            ph1, ph2 = rh.uniform(0, 6), rh.uniform(0, 6)
            pts = [0, HH]
            for x in range(0, W + 11, 10):
                pts += [x, HH - 16 - 10 * (1 + math.sin(x / 70 + ph1)) - 6 * (1 + math.sin(x / 23 + ph2))]
            pts += [W, HH]
            hdr.create_polygon(pts, fill=g["hills"], outline="")
        head_text()
        ns["fx"] = []
        fx = g.get("fx")
        if fx:
            for _ in range(int(fx["n"])):
                col = random.choice(fx["cols"])
                if fx["shape"] == "line":
                    iid = hdr.create_line(0, 0, 0, 0, fill=col)
                elif fx["shape"] == "ring":
                    iid = hdr.create_oval(0, 0, 1, 1, outline=col, fill="")
                else:
                    iid = hdr.create_oval(0, 0, 1, 1, fill=col, outline="")
                ns["fx"].append({"id": iid, "x": random.uniform(0, W), "y": random.uniform(0, HH),
                                 "r": random.uniform(*fx["size"]), "vx": random.uniform(*fx["vx"]),
                                 "vy": random.uniform(*fx["vy"]), "p": random.uniform(0, 6.28)})
        ns["flash"], ns["fl"] = None, 0
        if g.get("flash"):
            ns["flash"] = hdr.create_rectangle(0, 0, W, HH, fill="#dfe8ff", outline="", stipple="gray25",
                                               state="hidden")

    def tick_gen(t: float, W: int, ns: dict) -> None:
        g = ns["g"]
        for sid, ph, sp in ns["stars"]:
            hdr.itemconfig(sid, fill=_lerp(ns["sbase"], "#ffffff", 0.5 + 0.5 * math.sin(t * sp + ph)))
        if ns["orb"]:
            ids, cx, cy, rad = ns["orb"]
            k = 1 + 0.035 * math.sin(t * 1.3)
            for iid, sc in ids:
                r_ = rad * sc * k
                hdr.coords(iid, cx - r_, cy - r_, cx + r_, cy + r_)
        for pid, base, amp, wl, sp, th in ns["aur"]:
            top: list[float] = []
            bot: list[float] = []
            for x in range(0, W + 13, 12):
                y = base + amp * math.sin(x / wl + t * sp) + 6 * math.sin(x / (wl * 0.37) - t * sp * 1.7)
                top += [x, y]
                bot = [x, y + th * (0.7 + 0.3 * math.sin(x / 53 + t * 0.6))] + bot
            hdr.coords(pid, *(top + bot))
        fx = g.get("fx")
        if fx:
            shape, sway = fx["shape"], fx.get("sway", 0)
            for f in ns["fx"]:
                f["y"] += f["vy"]
                f["x"] += f["vx"] + math.sin(t * 1.3 + f["p"]) * sway
                if f["vy"] >= 0 and f["y"] > HH + 6:
                    f["y"], f["x"] = -6.0, random.uniform(0, W)
                elif f["vy"] < 0 and f["y"] < -6:
                    f["y"], f["x"] = HH + 6.0, random.uniform(0, W)
                if f["x"] > W + 10:
                    f["x"] = -10.0
                elif f["x"] < -10:
                    f["x"] = W + 10.0
                x, y, r_ = f["x"], f["y"], f["r"]
                if shape == "line":
                    hdr.coords(f["id"], x, y, x + f["vx"] * 2.2, y + f["vy"] * 2.2)
                elif shape == "petal":
                    hdr.coords(f["id"], x - r_ * 1.5, y - r_, x + r_ * 1.5, y + r_)
                else:
                    hdr.coords(f["id"], x - r_, y - r_, x + r_, y + r_)
        if ns["flash"] is not None:
            if ns["fl"] > 0:
                hdr.itemconfig(ns["flash"], state="normal" if ns["fl"] in (6, 4, 3) else "hidden")
                ns["fl"] -= 1
            elif random.random() < 0.004:
                ns["fl"] = 6
        tick_atmo(t, W, ns)

    def _with_atmo(scene: str, build, tick):
        def b(W: int, ns: dict, _build=build, _scene=scene) -> None:
            _build(W, ns)
            if _scene != "newyear":
                lay_atmo(W, ns, atmo_for(_scene))
        return b, tick

    SCENES = {
        key: _with_atmo(key, build, tick)
        for key, (build, tick) in {
            "gen": (build_gen, tick_gen),
            "newyear": (build_newyear, tick_newyear), "space": (build_space, tick_space),
            "matrix": (build_matrix, tick_matrix), "synth": (build_synth, tick_synth),
            "ocean": (build_ocean, tick_ocean), "sakura": (build_sakura, tick_sakura),
            "forest": (build_forest, tick_forest), "chess": (build_chess, tick_chess),
        }.items()
    }

    rebuild_job: list = [None]

    def draw_chip() -> None:
        txt = f"◐  Тема: {CONFIG['theme']}  ›"
        tid = hdr.create_text(32, 96, text=txt, anchor="w", fill=P["MUTED"],
                              font=("Segoe UI", 8, "bold"), tags="chip")
        bb = hdr.bbox(tid)
        if bb:
            rid = hdr.create_rectangle(bb[0] - 8, bb[1] - 3, bb[2] + 8, bb[3] + 3, fill=P["PANEL"],
                                       outline=P["LINE"], tags="chip")
            hdr.tag_lower(rid, tid)
        hdr.tag_bind("chip", "<Button-1>", lambda e: cycle_theme())
        hdr.tag_bind("chip", "<Enter>", lambda e: hdr.config(cursor="hand2"))
        hdr.tag_bind("chip", "<Leave>", lambda e: hdr.config(cursor=""))

    def rebuild_header() -> None:
        rebuild_job[0] = None
        W = hdr.winfo_width()
        if W < 50:
            W = 700
        hdr.delete("all")
        ns: dict = {}
        scene_state["ns"] = ns
        build, tick_fn = SCENES[THEMES[str(CONFIG["theme"])]["scene"]]
        scene_state["tick"] = tick_fn
        build(W, ns)
        draw_chip()

    def schedule_rebuild(_e=None) -> None:
        if rebuild_job[0] is not None:
            try:
                root.after_cancel(rebuild_job[0])
            except Exception:
                pass
        rebuild_job[0] = root.after(80, rebuild_header)

    rebuild_header()
    hdr.bind("<Configure>", schedule_rebuild)

    # ------------------------------------------------------------ каркас окна
    def rrect(cv, x1, y1, x2, y2, r, **kw):
        """Скруглённый прямоугольник на Canvas."""
        r = max(1, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
               x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return cv.create_polygon(pts, smooth=True, **kw)

    nav = tk.Frame(root, bg=BG)                       # вкладки (наполняются ниже)
    nav.pack(fill="x", padx=24, pady=(10, 0))
    footer = tk.Frame(root, bg=BG)                    # статус + «Запустить» — видны на любой вкладке
    footer.pack(side="bottom", fill="x", padx=24, pady=(0, 14))
    tk.Frame(root, bg=LINE, height=1).pack(side="bottom", fill="x", padx=24)
    pages = tk.Frame(root, bg=BG)                     # все страницы лежат в одной ячейке, поднимается нужная
    pages.pack(fill="both", expand=True, padx=24, pady=(10, 10))
    pages.rowconfigure(0, weight=1)
    pages.columnconfigure(0, weight=1)
    body = tk.Frame(pages, bg=BG)                     # страница «Партия»
    body.grid(row=0, column=0, sticky="nsew")
    body.columnconfigure(0, weight=1)
    ui_state: dict = {"fen": chess.STARTING_FEN, "pgn": ""}

    v = {
        "stockfish": tk.StringVar(), "maia": tk.StringVar(), "maia_weights": tk.StringVar(),
        "maia_elo": tk.StringVar(), "maia_tol": tk.StringVar(), "browser": tk.StringVar(), "site": tk.StringVar(),
        "mode": tk.StringVar(), "style": tk.StringVar(),
        "auto": tk.BooleanVar(), "full": tk.BooleanVar(), "center": tk.BooleanVar(),
        "elo": tk.StringVar(), "skill": tk.StringVar(), "multipv": tk.StringVar(),
        "tol": tk.StringVar(), "rand": tk.StringVar(), "blunder": tk.StringVar(),
        "analyse": tk.StringVar(), "min": tk.StringVar(), "max": tk.StringVar(),
        "autostart": tk.BooleanVar(), "sound": tk.BooleanVar(), "sndfile": tk.StringVar(),
        "msound": tk.BooleanVar(), "mfile": tk.StringVar(),
        "report": tk.BooleanVar(), "rtime": tk.StringVar(), "pacing": tk.BooleanVar(),
        "premove": tk.BooleanVar(), "pm_safe": tk.BooleanVar(),
        "lowtime": tk.BooleanVar(), "lowtime_sec": tk.StringVar(), "any_pos": tk.BooleanVar(),
        "pm_depth": tk.StringVar(),
        "badges": tk.BooleanVar(), "badge_acc": tk.StringVar(), "acc": tk.StringVar(),
        "arrows": tk.BooleanVar(),
        "opening": tk.StringVar(), "theme": tk.StringVar(),
        "theory": tk.BooleanVar(), "show_open": tk.BooleanVar(), "adapt": tk.BooleanVar(),
        "guard": tk.BooleanVar(), "evbar": tk.BooleanVar(), "topmost": tk.BooleanVar(),
        "compact": tk.BooleanVar(),
    }

    BADGE_ACC = [("Быстро · 0.05 с", 0.05), ("Средне · 0.12 с", 0.12),
                 ("Точно · 0.4 с", 0.4), ("Очень точно · 1 с", 1.0)]
    BADGE_ACC_BY_LABEL = dict(BADGE_ACC)

    def badge_acc_label(t: float) -> str:
        return min(BADGE_ACC, key=lambda it: abs(it[1] - t))[0]

    NO_BOOK = "Без книги"
    OPEN_LABEL = {
        n: f"{'Гамбит' if o['kind'] == 'gambit' else 'Защита'} · {opening_label(n)}"
        for n, o in OPENINGS.items()
    }
    OPEN_BY_LABEL = {lab: n for n, lab in OPEN_LABEL.items()}
    OPEN_VALUES = [NO_BOOK] + list(OPEN_LABEL.values())

    loading = [False]

    def fill_form() -> None:
        loading[0] = True
        try:
            v["stockfish"].set(str(CONFIG["stockfish"]))
            v["maia"].set(str(CONFIG.get("maia") or ""))
            v["maia_weights"].set(str(CONFIG.get("maia_weights") or ""))
            v["maia_elo"].set(str(CONFIG.get("maia_elo") or 1500))
            v["maia_tol"].set(str(CONFIG.get("maia_tolerance", 70)))
            v["browser"].set(str(CONFIG.get("browser") or ""))
            v["site"].set(str(CONFIG["site"]))
            v["mode"].set(str(CONFIG["mode"]))
            v["style"].set(STYLE_LABELS.get(CONFIG["style"], STYLE_LABELS["best"]))
            v["auto"].set(bool(CONFIG["auto_play"]))
            v["full"].set(bool(CONFIG["full_strength"]))
            v["center"].set(bool(CONFIG["offset_from_center"]))
            v["elo"].set(str(CONFIG["elo"]))
            v["skill"].set(str(CONFIG["skill_level"]))
            v["multipv"].set(str(CONFIG["multipv"]))
            v["tol"].set(str(CONFIG["tolerance"]))
            v["rand"].set(f"{float(CONFIG['human_randomness']) * 100:g}")
            v["blunder"].set(f"{float(CONFIG['blunder_chance']) * 100:g}")
            v["analyse"].set(str(CONFIG["analyse_time"]))
            v["min"].set(str(CONFIG["min_think"]))
            v["max"].set(str(CONFIG["max_think"]))
            v["autostart"].set(bool(CONFIG.get("auto_start", True)))
            v["sound"].set(bool(CONFIG.get("sound_on", True)))
            v["sndfile"].set(str(CONFIG.get("brilliant_sound") or ""))
            v["msound"].set(bool(CONFIG.get("mate_sound_on", True)))
            v["mfile"].set(str(CONFIG.get("mate_sound") or ""))
            v["report"].set(bool(CONFIG.get("auto_report", True)))
            v["rtime"].set(str(CONFIG.get("report_time", 0.4)))
            v["pacing"].set(bool(CONFIG.get("human_pacing", False)))
            v["premove"].set(bool(CONFIG.get("premove", True)))
            v["pm_safe"].set(bool(CONFIG.get("premove_safe", True)))
            v["lowtime"].set(bool(CONFIG.get("lowtime_premove", True)))
            v["lowtime_sec"].set(str(CONFIG.get("lowtime_sec", 1.5)))
            v["any_pos"].set(bool(CONFIG.get("any_position", True)))
            v["pm_depth"].set(str(CONFIG.get("premove_depth", 2)))
            v["acc"].set(str(CONFIG.get("target_accuracy", 100)))
            v["badges"].set(bool(CONFIG.get("move_badges", True)))
            v["arrows"].set(bool(CONFIG.get("hint_arrows", True)))
            v["badge_acc"].set(badge_acc_label(float(CONFIG.get("badge_time", 0.12))))
            cur = str(CONFIG.get("opening") or "")
            v["opening"].set(OPEN_LABEL.get(cur, NO_BOOK))
            v["theme"].set(str(CONFIG["theme"]))
            v["theory"].set(bool(CONFIG.get("theory_any", True)))
            v["show_open"].set(bool(CONFIG.get("show_opening", True)))
            v["adapt"].set(bool(CONFIG.get("book_adapt", False)))
            v["guard"].set(bool(CONFIG.get("blunder_guard", True)))
            v["evbar"].set(bool(CONFIG.get("eval_bar", True)))
            v["topmost"].set(bool(CONFIG.get("topmost", False)))
            v["compact"].set(bool(CONFIG.get("compact", False)))
        finally:
            loading[0] = False

    def read_form() -> str | None:
        """Читает форму в CONFIG и сохраняет. Возвращает текст ошибки или None."""
        try:
            elo = int(v["elo"].get().strip())
            skill = int(v["skill"].get().strip())
            multipv = int(v["multipv"].get().strip())
            tol = int(v["tol"].get().strip())
            rnd_ = _num(v["rand"].get().replace("%", "")) / 100  # в окне проценты, в CONFIG доли 0–1
            blunder = _num(v["blunder"].get().replace("%", "")) / 100
            min_think = _num(v["min"].get())
            max_think = _num(v["max"].get())
            analyse = _num(v["analyse"].get())
            rtime = _num(v["rtime"].get())
            lt_sec = _num(v["lowtime_sec"].get())
            pm_depth = int(v["pm_depth"].get().strip() or "1")
            maia_elo = int(v["maia_elo"].get().strip() or "1500")
            maia_tol = int(v["maia_tol"].get().strip() or "70")
            acc_t = int(v["acc"].get().strip() or "100")
        except ValueError:
            return "Проверь числовые поля"
        if not 0 <= skill <= 20:
            return "Skill Level: 0–20"
        if not 1 <= multipv <= 16:
            return "MultiPV: 1–16"
        if not 0 <= tol <= 500:
            return "Допуск: 0–500"
        if not 0 <= rnd_ <= 1 or not 0 <= blunder <= 1:
            return "Случайность и шанс зевка: 0–100%"
        if analyse <= 0 or min_think < 0 or max_think < 0:
            return "Время анализа должно быть > 0"
        if rtime <= 0:
            return "Время отчёта должно быть > 0"
        if lt_sec <= 0:
            return "Порог цейтнота должен быть > 0"
        if not 1 <= pm_depth <= 3:
            return "Глубина премува: 1–3"
        if not 600 <= maia_elo <= 2600:
            return "Maia Elo: 600–2600"
        if not 1 <= acc_t <= 100:
            return "Точность: 1–100"
        if not 0 <= maia_tol <= 500:
            return "Допуск Maia: 0–500"
        site = v["site"].get().strip()
        if site not in ("chess.com", "lichess"):
            return "Сайт: chess.com или lichess"
        style_key = STYLE_BY_LABEL.get(v["style"].get(), "best")
        CONFIG.update({
            "stockfish": v["stockfish"].get().strip().strip('"'),
            "maia": v["maia"].get().strip().strip('"'),
            "maia_weights": v["maia_weights"].get().strip().strip('"'),
            "maia_elo": maia_elo,
            "maia_tolerance": maia_tol,
            "use_maia": style_key == "maia" or bool(CONFIG.get("use_maia")),
            "browser": v["browser"].get().strip().strip('"'),
            "site": site,
            "mode": v["mode"].get(),
            "style": style_key,
            "auto_play": bool(v["auto"].get()),
            "full_strength": bool(v["full"].get()),
            "offset_from_center": bool(v["center"].get()),
            "elo": elo,
            "skill_level": skill,
            "multipv": multipv,
            "tolerance": tol,
            "human_randomness": rnd_,
            "blunder_chance": blunder,
            "min_think": min_think,
            "max_think": max_think,
            "analyse_time": analyse,
            "auto_start": bool(v["autostart"].get()),
            "sound_on": bool(v["sound"].get()),
            "brilliant_sound": v["sndfile"].get().strip().strip('"'),
            "mate_sound_on": bool(v["msound"].get()),
            "mate_sound": v["mfile"].get().strip().strip('"'),
            "auto_report": bool(v["report"].get()),
            "report_time": rtime,
            "target_accuracy": acc_t,
            "move_badges": bool(v["badges"].get()),
            "hint_arrows": bool(v["arrows"].get()),
            "badge_time": BADGE_ACC_BY_LABEL.get(v["badge_acc"].get(), 0.12),
            "human_pacing": bool(v["pacing"].get()),
            "premove": bool(v["premove"].get()),
            "premove_safe": bool(v["pm_safe"].get()),
            "lowtime_premove": bool(v["lowtime"].get()),
            "lowtime_sec": lt_sec,
            "premove_depth": pm_depth,
            "any_position": bool(v["any_pos"].get()),
            "opening": OPEN_BY_LABEL.get(v["opening"].get(), ""),
            "theory_any": bool(v["theory"].get()),
            "show_opening": bool(v["show_open"].get()),
            "book_adapt": bool(v["adapt"].get()),
            "blunder_guard": bool(v["guard"].get()),
            "eval_bar": bool(v["evbar"].get()),
            "topmost": bool(v["topmost"].get()),
            "compact": bool(v["compact"].get()),
        })
        try:
            save_settings()
        except Exception as exc:
            return f"Не сохранил: {exc}"
        return None

    fill_form()
    thread_ref: dict[str, threading.Thread | None] = {"t": None}

    def running() -> bool:
        t = thread_ref["t"]
        return t is not None and t.is_alive()

    # --- режим и дебют
    cap(body, "Режим").grid(row=0, column=0, sticky="w")
    mode_cb = combo(body, v["mode"], MODE_NAMES, width=30)
    mode_cb.grid(row=1, column=0, sticky="ew", pady=(3, 0))
    mode_hint = tk.Label(body, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9),
                         anchor="w", justify="left", wraplength=620)
    mode_hint.grid(row=2, column=0, sticky="w", pady=(4, 0))

    cap(body, "Дебют").grid(row=3, column=0, sticky="w", pady=(12, 0))
    opening_cb = combo(body, v["opening"], OPEN_VALUES, width=30)
    opening_cb.grid(row=4, column=0, sticky="ew", pady=(3, 0))

    # --- сайт + сила Maia
    pair = tk.Frame(body, bg=BG)
    pair.grid(row=5, column=0, sticky="ew", pady=(12, 0))
    pair.columnconfigure(0, weight=1)
    pair.columnconfigure(1, weight=1)
    c1 = tk.Frame(pair, bg=BG)
    c1.grid(row=0, column=0, sticky="ew", padx=(0, 10))
    cap(c1, "Сайт").pack(anchor="w")
    combo(c1, v["site"], ("chess.com", "lichess"), width=12).pack(fill="x", pady=(3, 0))
    c2 = tk.Frame(pair, bg=BG)
    c2.grid(row=0, column=1, sticky="ew", padx=(10, 0))
    cap(c2, "Сила Maia (Elo)").pack(anchor="w")
    combo(c2, v["maia_elo"], [str(e) for e in MAIA_ELOS], width=12).pack(fill="x", pady=(3, 0))

    # --- переключатели
    tg = tk.Frame(body, bg=BG)
    tg.grid(row=6, column=0, sticky="w", pady=(14, 0))
    Toggle(tg, v["auto"], "Автоходы").pack(side="left", padx=(0, 22))
    Toggle(tg, v["autostart"], "Авто-старт").pack(side="left", padx=(0, 22))
    Toggle(tg, v["premove"], "Премувы").pack(side="left")

    tk.Frame(body, bg=LINE, height=1).grid(row=7, column=0, sticky="ew", pady=(16, 12))

    # --- статус
    lbl: dict[str, tk.Label] = {}
    srow = tk.Frame(footer, bg=BG)
    srow.pack(side="left", fill="x", expand=True)
    dot = tk.Canvas(srow, width=16, height=16, bg=BG, highlightthickness=0)
    dot.pack(side="left", padx=(0, 8))
    dot_id = dot.create_oval(4, 4, 12, 12, fill=MUTED, outline="")
    lbl["state"] = tk.Label(srow, text="—", bg=BG, fg=SNOW, font=("Segoe UI", 11, "bold"),
                            anchor="w", justify="left", wraplength=430)
    lbl["state"].pack(side="left", fill="x")

    stats = tk.Frame(body, bg=BG)
    stats.grid(row=9, column=0, sticky="ew", pady=(10, 0))
    for i, (key, title) in enumerate((("color", "Мы играем"), ("eval", "Оценка"),
                                      ("best", "Лучший ход"), ("mate", "Мат"))):
        stats.columnconfigure(i, weight=1)
        cell = tk.Frame(stats, bg=BG)
        cell.grid(row=0, column=i, sticky="w")
        cap(cell, title).pack(anchor="w")
        lbl[key] = tk.Label(cell, text="—", bg=BG, fg=GOLD, font=("Segoe UI", 11, "bold"),
                            anchor="w", wraplength=150)
        lbl[key].pack(anchor="w")
    # --- название дебюта (работает для любого известного дебюта)
    open_row = tk.Frame(body, bg=BG)
    open_row.grid(row=10, column=0, sticky="ew", pady=(8, 0))
    cap(open_row, "Дебют на доске").pack(anchor="w")
    lbl["opening"] = tk.Label(open_row, text="—", bg=BG, fg=GOLD, font=("Segoe UI", 11, "bold"),
                              anchor="w", justify="left", wraplength=800)
    lbl["opening"].pack(anchor="w")

    # --- шкала преимущества: мы слева (зелёное), соперник справа (красное)
    evbar_row = tk.Frame(body, bg=BG)
    evbar_row.grid(row=11, column=0, sticky="ew", pady=(8, 0))
    cap(evbar_row, "Преимущество · мы слева, соперник справа").pack(anchor="w")
    evbar = tk.Canvas(evbar_row, height=16, bg=BG, highlightthickness=0)
    evbar.pack(fill="x", pady=(3, 0))
    evbar_val: dict = {"cp": None, "txt": "—"}

    def draw_evbar(_e=None) -> None:
        evbar.delete("all")
        w = evbar.winfo_width()
        if w < 20:
            return
        cp = evbar_val["cp"]
        share = 0.5 if cp is None else max(0.02, min(0.98, win_pct(cp) / 100))
        evbar.config(bg=P["BG"])
        rrect(evbar, 0, 0, w, 16, 7, fill=P["RED"], outline="")
        rrect(evbar, 0, 0, max(16, w * share), 16, 7, fill=P["GREEN"], outline="")
        evbar.create_line(w / 2, 3, w / 2, 13, fill=P["BG"])
        evbar.create_text(w / 2, 8, text=evbar_val["txt"], fill="#ffffff", font=("Segoe UI", 8, "bold"))

    def set_evbar(text: str) -> None:
        t = (text or "").strip().lower()
        cp: float | None
        if t.startswith("нам мат"):
            cp = -10000.0
        elif t.startswith("мат"):
            cp = 10000.0
        else:
            try:
                cp = float(t.replace(",", ".")) * 100
            except ValueError:
                cp = None
        if cp is None and t not in ("", "—"):
            return  # «книга» и прочий текст — оставляем прошлое значение
        evbar_val["cp"], evbar_val["txt"] = cp, ("—" if cp is None else text.strip())
        draw_evbar()

    evbar.bind("<Configure>", draw_evbar)
    tog_reg.append(type("EvbarRefresh", (), {"refresh": lambda self: draw_evbar()})())

    lbl["moves"] = tk.Label(body, text="—", bg=BG, fg=MUTED, font=("Consolas", 9),
                            anchor="w", justify="left", wraplength=800)
    lbl["moves"].grid(row=12, column=0, sticky="w", pady=(8, 0))

    def copy_text(text: str, what: str) -> None:
        if not text or text == "—":
            toast("Пока нечего копировать", P["ERR"])
            return
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update_idletasks()
        toast(f"✓ Скопировано: {what}")

    def open_lichess() -> None:
        import webbrowser
        webbrowser.open("https://lichess.org/analysis/" + ui_state["fen"].replace(" ", "_"))

    tools = tk.Frame(body, bg=BG)
    tools.grid(row=13, column=0, sticky="w", pady=(10, 0))
    Btn(tools, "⧉  FEN", lambda: copy_text(ui_state["fen"], "FEN"), bold=False, padx=12, pady=5).pack(side="left")
    Btn(tools, "⧉  Ходы", lambda: copy_text(ui_state["pgn"], "ходы"), bold=False, padx=12, pady=5).pack(
        side="left", padx=8)
    Btn(tools, "↗  Анализ на Lichess", open_lichess, bold=False, padx=12, pady=5).pack(side="left")

    # --- журнал (свёрнут)
    logrow = tk.Frame(body, bg=BG)
    logrow.grid(row=14, column=0, sticky="ew", pady=(10, 0))
    log_link = tk.Label(logrow, text="Журнал ▾", bg=BG, fg=BLUE, cursor="hand2",
                        font=("Segoe UI", 9, "bold"))
    log_link.pack(side="left")
    last_line = tk.Label(logrow, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
    last_line.pack(side="left", padx=(10, 0), fill="x")

    logwrap = tk.Frame(body, bg=BG)
    logbox = scrolledtext.ScrolledText(
        logwrap, height=8, state="disabled", font=("Consolas", 9), bg=PANEL, fg=P["LOGFG"],
        insertbackground=SNOW, relief="flat", highlightthickness=1, highlightbackground=LINE,
        selectbackground=P["SEL"],
    )
    logbox.pack(fill="both", expand=True)
    log_open = [False]

    def toggle_log(_e=None) -> None:
        if log_open[0]:
            logwrap.grid_remove()
            log_link.config(text="Журнал ▾")
        else:
            logwrap.grid(row=15, column=0, sticky="nsew", pady=(6, 0))
            log_link.config(text="Журнал ▴")
        log_open[0] = not log_open[0]
        root.geometry("")

    log_link.bind("<Button-1>", toggle_log)

    def append_log(text: str) -> None:
        logbox.config(state="normal")
        logbox.insert("end", time.strftime("%H:%M:%S ") + text + "\n")
        logbox.see("end")
        logbox.config(state="disabled")
        short = text.replace("\n", " ")
        last_line.config(text=short if len(short) <= 80 else short[:77] + "…")

    # --- кнопки + «тост» автоприменения
    btns = tk.Frame(footer, bg=BG)
    btns.pack(side="right")
    main_btn = Btn(btns, "Запустить", None, bg="GREEN", hover="GREEN_H", fg="#ffffff", padx=26)
    main_btn.pack(side="left")
    go_btn = Btn(btns, "Начать партию", None, bg="ACCENT", hover="ACCENT_H", fg="#2a1d00")
    toast_lbl = tk.Label(btns, text="", bg=BG, fg=P["LIVE"], font=("Segoe UI", 9, "bold"))
    toast_lbl.pack(side="left", padx=14)
    report_btn = Btn(btns, "Отчёт", None, bold=False)
    report_btn.pack(side="right", padx=(0, 8))

    toast_tok = [0]

    def toast(text: str, color: str | None = None) -> None:
        color = color or P["LIVE"]
        toast_tok[0] += 1
        tok = toast_tok[0]
        toast_lbl.config(text=text, fg=color)

        def fade(i: int = 0) -> None:
            if tok != toast_tok[0]:
                return
            try:
                if i > 10:
                    toast_lbl.config(text="")
                    return
                toast_lbl.config(fg=_lerp(color, P["BG"], i / 10))
                root.after(40, lambda: fade(i + 1))
            except tk.TclError:
                pass

        root.after(1400, fade)

    # =================================================================== вкладки
    DEFAULT_HINT = "Наведи на модуль — увидишь описание.  Клик по карточке включает и выключает.  ● — новые модули."
    PH_SEARCH = "Поиск модулей и настроек"
    CATS = [("Все", "▦"), ("Игра", "♟"), ("Анализ", "◉"), ("Визуал", "✦"), ("Звук", "♪"), ("Прочее", "⋯")]
    SORTS = ["А → Я", "Я → А", "Сначала включённые", "Как в списке"]
    # var — ключ в v{}; new — модуль, которого раньше не было
    MODULES = [
        dict(var="auto", name="Автоходы", icon="♟", cat="Игра", kw="клик ходы играть подсказки",
             desc="Бот сам делает ходы на доске. Выключено — только подсказки."),
        dict(var="autostart", name="Авто-старт", icon="▶", cat="Игра", kw="старт запуск начало",
             desc="Начинает играть сам, как только видит позицию на доске."),
        dict(var="premove", name="Премувы", icon="⚡", cat="Игра", kw="премув заранее быстро",
             desc="Ставит ответный ход заранее, пока думает соперник."),
        dict(var="pm_safe", name="Умные премувы", icon="◈", cat="Игра", kw="премув безопасный",
             desc="Премув только если ответ годится против нескольких вероятных ходов соперника."),
        dict(var="lowtime", name="Цейтнот", icon="⏱", cat="Игра", kw="время часы флаг",
             desc="Когда на часах мало времени — ходит только премувами, без пауз."),
        dict(var="any_pos", name="Любая позиция", icon="◫", cat="Игра", kw="позиция fen старт",
             desc="Играть с любой позиции на доске, а не только с начальной."),
        dict(var="pacing", name="Темп человека", icon="◔", cat="Игра", kw="пауза задержка думать",
             desc="Паузы перед ходом зависят от сложности позиции."),
        dict(var="full", name="Полная сила", icon="✚", cat="Игра", kw="elo skill сила",
             desc="Stockfish без ограничения Elo и Skill Level."),
        dict(var="guard", name="Страж зевков", icon="⛨", cat="Игра", new=True, kw="зевок ошибка защита проверка",
             desc="Перепроверяет выбранный ход и не даёт сыграть явный зевок. "
                  "Не работает при целевой точности < 100 и в режиме «Слабее по Elo»."),
        dict(var="adapt", name="Адаптация книги", icon="⇄", cat="Игра", new=True, kw="дебют книга свернул гамбит защита",
             desc="Соперник свернул с выбранной линии — бот переходит на другой дебют того же типа из книги."),
        dict(var="arrows", name="Стрелки подсказок", icon="➶", cat="Анализ", new=True,
             kw="подсказка стрелка лучший ход варианты",
             desc="Режим подсказок: на доске стрелки — зелёная лучший ход, синяя и жёлтая альтернативы, "
                  "у каждой оценка. Число вариантов и время расчёта — hint_lines / hint_time в файле настроек."),
        dict(var="badges", name="Значки ходов", icon="★", cat="Анализ", kw="оценка бриллиант ошибка значок",
             desc="Оценка каждого хода прямо на доске: ★ ! ?! ? ?? и «книга»."),
        dict(var="report", name="Автоотчёт", icon="▤", cat="Анализ", kw="отчёт точность pgn партия",
             desc="После партии показывает отчёт: точность, ошибки, график оценки."),
        dict(var="theory", name="Теория везде", icon="❖", cat="Анализ", new=True, kw="дебют книга теория значок",
             desc="Значок «книга» для хода из ЛЮБОГО известного дебюта — и чужого, и при транспозиции, "
                  "а не только выбранного в списке."),
        dict(var="show_open", name="Название дебюта", icon="✎", cat="Анализ", new=True, kw="дебют название теория",
             desc="Показывает в окне, какой дебют на доске, и пишет в журнал, когда теория закончилась."),
        dict(var="evbar", name="Шкала оценки", icon="▮", cat="Визуал", new=True, kw="оценка преимущество полоса",
             desc="Полоса преимущества на странице «Партия»: мы слева, соперник справа."),
        dict(var="compact", name="Компактный вид", icon="▭", cat="Визуал", new=True, kw="шапка анимация маленькое окно",
             desc="Прячет анимированную шапку — окно становится ниже."),
        dict(var="sound", name="Звук бриллианта", icon="♪", cat="Звук", kw="звук бриллиант",
             desc="Звук, когда бот находит бриллиантовый ход."),
        dict(var="msound", name="Звук мата", icon="♫", cat="Звук", kw="звук мат",
             desc="Звук, когда Stockfish находит мат в N."),
        dict(var="topmost", name="Поверх окон", icon="⤒", cat="Прочее", new=True, kw="окно поверх закрепить",
             desc="Окно ассистента всегда поверх остальных."),
        dict(var="center", name="Клик со сдвигом", icon="◎", cat="Прочее", kw="клик центр смещение",
             desc="Клик по клетке со случайным смещением от центра."),
    ]
    CARD_PX = 48
    card_fonts = [tkfont.Font(family="Segoe UI", size=s, weight="bold") for s in (10, 9, 8)]

    class ModCard(tk.Canvas):
        """Карточка модуля: иконка, название и анимированный переключатель."""

        def __init__(self, master, mod, var, hint_cb, wheel_cb):
            super().__init__(master, height=CARD_PX, bg=P["BG"], highlightthickness=0, cursor="hand2")
            self.mod, self.var, self.hint_cb = mod, var, hint_cb
            self.pos = 1.0 if var.get() else 0.0
            self.hov, self._hov_t = 0.0, 0.0
            self._job = None
            self.bind("<Configure>", lambda e: self._draw())
            self.bind("<Button-1>", lambda e: var.set(not var.get()))
            self.bind("<Enter>", lambda e: self._hover(1.0))
            self.bind("<Leave>", lambda e: self._hover(0.0))
            self.bind("<MouseWheel>", wheel_cb)
            self._tid = var.trace_add("write", lambda *a: self._kick())
            self.bind("<Destroy>", self._destroyed)
            tog_reg.append(self)

        def _destroyed(self, _e=None) -> None:
            try:
                self.var.trace_remove("write", self._tid)
            except Exception:
                pass

        def _hover(self, t: float) -> None:
            self._hov_t = t
            self.hint_cb(self.mod if t else None)
            self._kick()

        def _kick(self) -> None:
            if self._job is None:
                self._tick()

        def _tick(self) -> None:
            try:
                tp = 1.0 if self.var.get() else 0.0
                dp, dh = tp - self.pos, self._hov_t - self.hov
                if abs(dp) < 0.04 and abs(dh) < 0.04:
                    self.pos, self.hov, self._job = tp, self._hov_t, None
                else:
                    self.pos += dp * 0.4
                    self.hov += dh * 0.4
                    self._job = self.after(16, self._tick)
                self._draw()
            except tk.TclError:
                self._job = None

        def refresh(self) -> None:
            self._draw()

        def _draw(self) -> None:
            self.delete("all")
            w = self.winfo_width()
            if w < 40:
                return
            h = CARD_PX
            self.config(bg=P["BG"])
            rrect(self, 1, 1, w - 2, h - 2, 12, fill=_lerp(P["CARD"], P["CARD_H"], self.hov),
                  outline=_lerp(P["LINE"], P["ACCENT"], 0.55 * self.hov))
            rrect(self, 10, 10, 38, 38, 8, fill=P["PANEL"], outline="")
            self.create_text(24, 24, text=self.mod["icon"], font=("Segoe UI Symbol", 12),
                             fill=_lerp(P["MUTED"], P["ACCENT"], self.pos))
            if self.mod.get("new"):
                self.create_oval(32, 7, 39, 14, fill=P["ACCENT"], outline=P["CARD"])
            avail = w - 48 - 62
            fnt = card_fonts[-1]
            for f in card_fonts:
                if f.measure(self.mod["name"]) <= avail:
                    fnt = f
                    break
            self.create_text(48, 24, text=self.mod["name"], anchor="w", fill=P["SNOW"], font=fnt)
            sw, sh = 38, 20
            x0, y0 = w - 14 - sw, (h - sh) / 2
            col = _lerp(P["OFF"], P["GREEN"], self.pos)
            self.create_oval(x0, y0, x0 + sh, y0 + sh, fill=col, outline="")
            self.create_oval(x0 + sw - sh, y0, x0 + sw, y0 + sh, fill=col, outline="")
            self.create_rectangle(x0 + sh / 2, y0, x0 + sw - sh / 2, y0 + sh, fill=col, outline="")
            cx = x0 + sh / 2 + self.pos * (sw - sh)
            self.create_oval(cx - 7, y0 + 3, cx + 7, y0 + sh - 3, fill="#ffffff", outline="")

    # ---------------------------------------------------------------- страница «Модули»
    mods_page = tk.Frame(pages, bg=BG)
    mods_page.grid(row=0, column=0, sticky="nsew")
    mods_page.columnconfigure(0, weight=1)
    mods_page.rowconfigure(2, weight=1)

    mh = tk.Frame(mods_page, bg=BG)
    mh.grid(row=0, column=0, sticky="ew")
    tk.Label(mh, text="Модули", bg=BG, fg=SNOW, font=("Segoe UI", 15, "bold")).pack(side="left")
    sort_var = tk.StringVar(value=SORTS[0])
    combo(mh, sort_var, SORTS, width=18).pack(side="right")
    count_lbl = tk.Label(mh, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
    count_lbl.pack(side="right", padx=(0, 12))

    fr = tk.Frame(mods_page, bg=BG)
    fr.grid(row=1, column=0, sticky="ew", pady=(10, 0))
    cat_sel = ["Все"]
    pills_f = tk.Frame(fr, bg=P["PANEL"], padx=3, pady=3)
    pills_f.pack(side="left")
    pill_btns: dict = {}
    for cname, cicon in CATS:
        pb = Btn(pills_f, f"{cicon} {cname}", (lambda c=cname: set_cat(c)), bg="PANEL", hover="CARD",
                 padx=11, pady=4, bold=False)
        pb.pack(side="left", padx=1)
        pill_btns[cname] = pb

    sbox = tk.Frame(fr, bg=P["CARD"], padx=8, pady=3, highlightthickness=1,
                    highlightbackground=P["LINE"], highlightcolor=P["ACCENT"])
    sbox.pack(side="left", fill="x", expand=True, padx=(12, 0))
    tk.Label(sbox, text="⌕", bg=P["CARD"], fg=P["MUTED"], font=("Segoe UI Symbol", 11)).pack(side="left")
    q_var = tk.StringVar(value=PH_SEARCH)
    q_ent = tk.Entry(sbox, textvariable=q_var, bg=P["CARD"], fg=P["MUTED"], insertbackground=P["SNOW"],
                     relief="flat", bd=0, highlightthickness=0, font=("Segoe UI", 10))
    q_ent.pack(side="left", fill="x", expand=True, padx=(6, 0), ipady=3)

    def q_text() -> str:
        t = q_var.get()
        return "" if t == PH_SEARCH else t.strip().lower()

    def q_focus_in(_e=None) -> None:
        if q_var.get() == PH_SEARCH:
            q_var.set("")
        q_ent.config(fg=P["SNOW"])

    def q_focus_out(_e=None) -> None:
        if not q_var.get().strip():
            q_var.set(PH_SEARCH)
            q_ent.config(fg=P["MUTED"])

    q_ent.bind("<FocusIn>", q_focus_in)
    q_ent.bind("<FocusOut>", q_focus_out)

    grid_wrap = tk.Frame(mods_page, bg=BG)
    grid_wrap.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
    mcv = tk.Canvas(grid_wrap, bg=BG, highlightthickness=0, bd=0, width=860, height=300)
    msb = ttk.Scrollbar(grid_wrap, orient="vertical", command=mcv.yview)
    mcv.configure(yscrollcommand=msb.set)
    msb.pack(side="right", fill="y")
    mcv.pack(side="left", fill="both", expand=True)
    mgrid = tk.Frame(mcv, bg=BG)
    mwin = mcv.create_window((0, 0), window=mgrid, anchor="nw")
    mgrid.bind("<Configure>", lambda e: mcv.configure(scrollregion=mcv.bbox("all")))

    mod_hint = tk.Label(mods_page, text=DEFAULT_HINT, bg=BG, fg=MUTED, font=("Segoe UI", 9),
                        anchor="w", justify="left", wraplength=840)
    mod_hint.grid(row=3, column=0, sticky="ew", pady=(8, 0))
    empty_lbl = tk.Label(mgrid, text="Ничего не найдено", bg=BG, fg=MUTED, font=("Segoe UI", 11))

    def on_mwheel(e) -> None:
        if mgrid.winfo_reqheight() > mcv.winfo_height():
            mcv.yview_scroll(-2 if e.delta > 0 else 2, "units")

    def on_card_hint(mod) -> None:
        mod_hint.config(text=f"{mod['name']} — {mod['desc']}" if mod else DEFAULT_HINT)

    cards = {m["var"]: ModCard(mgrid, m, v[m["var"]], on_card_hint, on_mwheel) for m in MODULES}
    for wdg in (mcv, mgrid, empty_lbl):
        wdg.bind("<MouseWheel>", on_mwheel)

    def mod_visible(m: dict) -> bool:
        if cat_sel[0] != "Все" and m["cat"] != cat_sel[0]:
            return False
        t = q_text()
        return not t or t in f"{m['name']} {m['desc']} {m['kw']} {m['cat']}".lower()

    def update_count(*_a) -> None:
        on = sum(1 for m in MODULES if v[m["var"]].get())
        count_lbl.config(text=f"включено {on} из {len(MODULES)}")

    def relayout(*_a) -> None:
        cols = 3 if mcv.winfo_width() >= 690 else 2
        for c in range(3):
            mgrid.columnconfigure(c, weight=1 if c < cols else 0, uniform="mc" if c < cols else "")
        shown = [m for m in MODULES if mod_visible(m)]
        mode = sort_var.get()
        if mode == SORTS[0]:
            shown.sort(key=lambda m: m["name"].lower())
        elif mode == SORTS[1]:
            shown.sort(key=lambda m: m["name"].lower(), reverse=True)
        elif mode == SORTS[2]:
            shown.sort(key=lambda m: (not v[m["var"]].get(), m["name"].lower()))
        for card in cards.values():
            card.grid_forget()
        for i, m in enumerate(shown):
            cards[m["var"]].grid(row=i // cols, column=i % cols, padx=4, pady=4, sticky="ew")
        if shown:
            empty_lbl.grid_forget()
        else:
            empty_lbl.grid(row=0, column=0, columnspan=3, pady=40)
        update_count()
        mgrid.update_idletasks()
        mcv.configure(scrollregion=mcv.bbox("all"))

    relayout_job: list = [None]

    def relayout_later(*_a) -> None:
        if relayout_job[0] is not None:
            try:
                root.after_cancel(relayout_job[0])
            except Exception:
                pass
        relayout_job[0] = root.after(30, lambda: (relayout_job.__setitem__(0, None), relayout()))

    def filter_changed(*_a) -> None:
        mcv.yview_moveto(0)
        relayout_later()

    def set_cat(name: str) -> None:
        cat_sel[0] = name
        for cn, cb in pill_btns.items():
            on = cn == name
            ic = dict(CATS)[cn]
            cb.restyle(f"{ic} {cn}", "CARD_H" if on else "PANEL", "CARD_H" if on else "CARD")
        filter_changed()

    def mcv_configure(e) -> None:
        mcv.itemconfigure(mwin, width=e.width)
        relayout_later()

    mcv.bind("<Configure>", mcv_configure)
    q_var.trace_add("write", filter_changed)
    sort_var.trace_add("write", filter_changed)
    for m in MODULES:
        v[m["var"]].trace_add("write", update_count)
    set_cat("Все")

    # ---------------------------------------------------------------- страница «Темы»
    themes_page = tk.Frame(pages, bg=BG)
    themes_page.grid(row=0, column=0, sticky="nsew")
    themes_page.columnconfigure(0, weight=1)
    th_head = tk.Frame(themes_page, bg=BG)
    th_head.grid(row=0, column=0, sticky="ew")
    tk.Label(th_head, text="Темы", bg=BG, fg=SNOW, font=("Segoe UI", 15, "bold")).pack(side="left")
    Btn(th_head, "Редактор темы…", lambda: open_theme_editor(), bold=False, padx=12, pady=5).pack(side="right")
    tk.Label(themes_page, text="Клик по карточке — тема применяется сразу и запоминается.", bg=BG, fg=MUTED,
             font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w", pady=(2, 8))
    th_grid = tk.Frame(themes_page, bg=BG)
    th_grid.grid(row=2, column=0, sticky="nsew")

    class ThemeChip(tk.Canvas):
        def __init__(self, master, name):
            super().__init__(master, height=64, bg=P["BG"], highlightthickness=0, cursor="hand2")
            self.name, self.hov = name, False
            self.bind("<Configure>", lambda e: self._draw())
            self.bind("<Button-1>", lambda e: set_theme(self.name))
            self.bind("<Enter>", lambda e: self._hover(True))
            self.bind("<Leave>", lambda e: self._hover(False))
            tog_reg.append(self)

        def _hover(self, on: bool) -> None:
            self.hov = on
            self._draw()

        def refresh(self) -> None:
            self._draw()

        def _draw(self) -> None:
            self.delete("all")
            w = self.winfo_width()
            th = THEMES.get(self.name)
            if w < 40 or not th:
                return
            pal = th["pal"]
            sel = self.name == CONFIG.get("theme")
            self.config(bg=P["BG"])
            rrect(self, 1, 1, w - 2, 62, 12, fill=pal["BG"], width=2 if sel else 1,
                  outline=pal["ACCENT"] if sel else (P["ACCENT"] if self.hov else pal["LINE"]))
            self.create_text(14, 22, text=self.name, anchor="w", fill=pal["SNOW"], font=("Segoe UI", 10, "bold"))
            for i, key in enumerate(("ACCENT", "GREEN", "BLUE", "RED")):
                self.create_oval(14 + i * 18, 40, 26 + i * 18, 52, fill=pal[key], outline="")
            if sel:
                self.create_text(w - 14, 22, text="✓", anchor="e", fill=pal["ACCENT"], font=("Segoe UI", 11, "bold"))

    for i, tname in enumerate(THEME_ORDER):
        ThemeChip(th_grid, tname).grid(row=i // 4, column=i % 4, padx=4, pady=4, sticky="ew")
    for c in range(4):
        th_grid.columnconfigure(c, weight=1, uniform="tc")

    # ---------------------------------------------------------------- страница «Профили»
    PROFILE_KEYS = (
        "mode", "style", "use_maia", "maia_elo", "elo", "skill_level", "full_strength", "multipv", "tolerance",
        "human_randomness", "blunder_chance", "min_think", "max_think", "analyse_time", "fast_poll",
        "human_pacing", "auto_play", "auto_start", "premove", "premove_safe", "lowtime_premove", "any_position",
        "offset_from_center", "sound_on", "mate_sound_on", "auto_report", "move_badges", "badge_time",
        "target_accuracy", "opening", "theory_any", "show_opening", "book_adapt", "blunder_guard", "eval_bar",
        "topmost", "compact", "site",
    )
    BUILTIN_PROFILES = {
        "Тренировка дебютов": (dict(auto_play=False, premove=False, move_badges=True, theory_any=True,
                                    show_opening=True, book_adapt=True, auto_report=True, eval_bar=True),
                               "Только подсказки, без автоходов: значки теории, название дебюта, "
                               "адаптация книги и отчёт."),
        "Максимум силы": (dict(_preset="Самый умный", blunder_guard=True, move_badges=True),
                          "Режим «Самый умный» + страж зевков."),
        "Быстрый блиц": (dict(_preset="Блиц", premove=True, lowtime_premove=True, auto_report=False),
                         "Режим «Блиц», премувы и цейтнот-режим."),
        "Тихий режим": (dict(sound_on=False, mate_sound_on=False, move_badges=False, auto_report=False),
                        "Без звуков, значков на доске и автоотчёта."),
    }

    def user_profiles() -> dict:
        p = CONFIG.get("profiles")
        return p if isinstance(p, dict) else {}

    prof_page = tk.Frame(pages, bg=BG)
    prof_page.grid(row=0, column=0, sticky="nsew")
    prof_page.columnconfigure(0, weight=1)
    prof_page.rowconfigure(3, weight=1)
    tk.Label(prof_page, text="Профили", bg=BG, fg=SNOW, font=("Segoe UI", 15, "bold")).grid(
        row=0, column=0, sticky="w")
    tk.Label(prof_page, text="Набор настроек (режим, модули, дебют) одним кликом. Свои профили хранятся в файле настроек.",
             bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w", pady=(2, 8))
    save_row = tk.Frame(prof_page, bg=BG)
    save_row.grid(row=2, column=0, sticky="ew")
    prof_name = tk.StringVar()
    ttk.Entry(save_row, textvariable=prof_name, width=28).pack(side="left", ipady=2)
    Btn(save_row, "＋  Сохранить текущие настройки", lambda: save_profile(), bg="GREEN", hover="GREEN_H",
        fg="#ffffff", padx=14, pady=6).pack(side="left", padx=(10, 0))

    lb_wrap = tk.Frame(prof_page, bg=BG)
    lb_wrap.grid(row=3, column=0, sticky="nsew", pady=(10, 0))
    prof_lb = tk.Listbox(lb_wrap, height=8, bg=P["CARD"], fg=P["SNOW"], selectbackground=P["SEL"],
                         selectforeground=P["SNOW"], relief="flat", bd=0, highlightthickness=1,
                         highlightbackground=P["LINE"], activestyle="none", font=("Segoe UI", 11))
    prof_sb = ttk.Scrollbar(lb_wrap, orient="vertical", command=prof_lb.yview)
    prof_lb.configure(yscrollcommand=prof_sb.set)
    prof_sb.pack(side="right", fill="y")
    prof_lb.pack(side="left", fill="both", expand=True)
    prof_info = tk.Label(prof_page, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w",
                         justify="left", wraplength=840)
    prof_info.grid(row=4, column=0, sticky="ew", pady=(8, 0))
    prof_btns = tk.Frame(prof_page, bg=BG)
    prof_btns.grid(row=5, column=0, sticky="w", pady=(8, 0))
    Btn(prof_btns, "Загрузить", lambda: load_selected(), padx=18, pady=6).pack(side="left")
    Btn(prof_btns, "Удалить", lambda: delete_selected(), bg="RED", hover="RED_H", fg="#ffffff",
        padx=18, pady=6).pack(side="left", padx=8)
    prof_items: list = []   # (имя, встроенный?)

    def refresh_profiles(select: str | None = None) -> None:
        prof_items.clear()
        prof_lb.delete(0, "end")
        for n in BUILTIN_PROFILES:
            prof_items.append((n, True))
            prof_lb.insert("end", f"★  {n}")
        for n in sorted(user_profiles()):
            prof_items.append((n, False))
            prof_lb.insert("end", f"●  {n}")
        if select:
            for i, (n, _b) in enumerate(prof_items):
                if n == select:
                    prof_lb.selection_set(i)
                    prof_lb.see(i)
        show_profile_info()

    def selected_profile():
        sel = prof_lb.curselection()
        return prof_items[sel[0]] if sel else None

    def show_profile_info(_e=None) -> None:
        it = selected_profile()
        if not it:
            prof_info.config(text="★ встроенные профили  ·  ● твои профили")
        elif it[1]:
            prof_info.config(text=BUILTIN_PROFILES[it[0]][1])
        else:
            prof_info.config(text=f"Свой профиль · параметров: {len(user_profiles().get(it[0], {}))}")

    def save_profile() -> None:
        name = prof_name.get().strip()[:32]
        if not name:
            toast("Введи название профиля", P["ERR"])
            return
        if name in BUILTIN_PROFILES:
            toast("Это имя занято встроенным профилем", P["ERR"])
            return
        err = read_form()
        if err:
            toast(err, P["ERR"])
            return
        profs = dict(user_profiles())
        profs[name] = {k: CONFIG[k] for k in PROFILE_KEYS if k in CONFIG}
        CONFIG["profiles"] = profs
        try:
            save_settings()
        except Exception as exc:  # noqa: BLE001
            toast(f"Не сохранил: {exc}", P["ERR"])
            return
        refresh_profiles(select=name)
        toast(f"✓ Профиль «{name}» сохранён")

    def apply_profile(name: str, builtin: bool) -> None:
        if builtin:
            data = dict(BUILTIN_PROFILES[name][0])
        else:
            data = dict(user_profiles().get(name) or {})
        pre = data.pop("_preset", None)
        if pre in PRESETS:
            CONFIG["human_pacing"] = False
            CONFIG["use_maia"] = False
            CONFIG.update(PRESETS[pre])
            CONFIG["mode"] = pre
            if CONFIG.get("style") == "maia":
                CONFIG["use_maia"] = True
        for k, val in data.items():
            if k in CONFIG:
                CONFIG[k] = val
        if CONFIG.get("mode") not in MODE_NAMES:
            CONFIG["mode"] = "Свой"
        if CONFIG.get("opening") not in OPENINGS:
            CONFIG["opening"] = ""
        fill_form()
        apply_now()
        relayout_later()
        toast(f"✓ Профиль «{name}» загружен")

    def load_selected(_e=None) -> None:
        it = selected_profile()
        if it:
            apply_profile(it[0], it[1])
        else:
            toast("Выбери профиль в списке", P["ERR"])

    def delete_selected() -> None:
        it = selected_profile()
        if not it:
            toast("Выбери профиль в списке", P["ERR"])
            return
        if it[1]:
            toast("Встроенные профили не удаляются", P["ERR"])
            return
        profs = dict(user_profiles())
        profs.pop(it[0], None)
        CONFIG["profiles"] = profs
        try:
            save_settings()
        except Exception:
            pass
        refresh_profiles()
        toast(f"Профиль «{it[0]}» удалён")

    prof_lb.bind("<<ListboxSelect>>", show_profile_info)
    prof_lb.bind("<Double-Button-1>", load_selected)
    refresh_profiles()

    # ---------------------------------------------------------------- вкладки
    TAB_TEXT = {"modules": "▦  Модули", "game": "♟  Партия", "themes": "◐  Темы", "profiles": "★  Профили"}
    page_frames = {"modules": mods_page, "game": body, "themes": themes_page, "profiles": prof_page}
    tab_btns: dict = {}
    active_tab = [""]

    def show_tab(name: str) -> None:
        if name not in page_frames:
            name = "modules"
        active_tab[0] = name
        CONFIG["last_tab"] = name
        page_frames[name].tkraise()
        for k, b in tab_btns.items():
            on = k == name
            b.restyle(TAB_TEXT[k], "CARD_H" if on else "BG", "CARD_H" if on else "CARD")
        if name == "modules":
            relayout_later()

    for tkey, ttext in TAB_TEXT.items():
        tb_ = Btn(nav, ttext, (lambda k=tkey: show_tab(k)), bg="BG", hover="CARD", padx=16, pady=7, bold=False)
        tb_.pack(side="left", padx=(0, 6))
        tab_btns[tkey] = tb_
    Btn(nav, "⚙  Настройки", lambda: open_settings(), bg="BG", hover="CARD", padx=16, pady=7,
        bold=False).pack(side="left")

    view_state = {"compact": None}

    def apply_view() -> None:
        """Применяет «визуальные» модули: поверх окон, компактный вид, шкала оценки, название дебюта."""
        try:
            root.attributes("-topmost", bool(CONFIG.get("topmost")))
        except tk.TclError:
            pass
        compact = bool(CONFIG.get("compact"))
        if view_state["compact"] is not compact:
            if compact:
                hdr.pack_forget()
            else:
                hdr.pack(fill="x", before=nav)
                schedule_rebuild()
            if view_state["compact"] is not None:
                root.geometry("")
            view_state["compact"] = compact
        (evbar_row.grid if CONFIG.get("eval_bar", True) else evbar_row.grid_remove)()
        (open_row.grid if CONFIG.get("show_opening", True) else open_row.grid_remove)()

    # ------------------------------------------------------------ смена темы
    RECOLOR_OPTS = ("bg", "fg", "background", "foreground", "highlightbackground", "highlightcolor",
                    "insertbackground", "selectbackground", "selectforeground", "activebackground",
                    "activeforeground", "troughcolor", "disabledforeground")

    def recolor(old: dict, new: dict) -> None:
        """Перекрашивает уже созданные tk-виджеты: старый цвет палитры -> новый."""
        mp = {old[k].lower(): new[k] for k in old if k in new}

        def walk(w) -> None:
            if not isinstance(w, ttk.Widget):
                for opt in RECOLOR_OPTS:
                    try:
                        cur = str(w.cget(opt)).lower()
                    except tk.TclError:
                        continue
                    if cur in mp:
                        try:
                            w.configure(**{opt: mp[cur]})
                        except tk.TclError:
                            pass
            for ch in w.winfo_children():
                walk(ch)

        walk(root)

    def refresh_popdowns() -> None:
        def walk(w) -> None:
            if isinstance(w, ttk.Combobox):
                lb = f"{w}.popdown.f.l"
                try:
                    root.tk.call(lb, "configure", "-background", P["CARD"], "-foreground", P["SNOW"],
                                 "-selectbackground", P["SEL"], "-selectforeground", P["SNOW"])
                except tk.TclError:
                    pass
            for ch in w.winfo_children():
                walk(ch)

        walk(root)

    def set_theme(name: str) -> None:
        if name not in THEMES:
            return
        old = dict(P)
        new = make_palette(name)
        CONFIG["theme"] = name
        P.clear()
        P.update(new)
        loading[0] = True
        v["theme"].set(name)
        loading[0] = False
        apply_styles()
        recolor(old, new)
        for b in list(btn_reg):
            try:
                b.refresh()
            except tk.TclError:
                btn_reg.remove(b)
        for tg_ in list(tog_reg):
            try:
                tg_.refresh()
            except tk.TclError:
                tog_reg.remove(tg_)
        refresh_popdowns()
        rebuild_header()
        try:
            save_settings()
        except Exception:
            pass

    def cycle_theme() -> None:
        i = THEME_ORDER.index(str(CONFIG["theme"])) if CONFIG["theme"] in THEME_ORDER else 0
        set_theme(THEME_ORDER[(i + 1) % len(THEME_ORDER)])

    # ------------------------------------------------- автоприменение настроек
    pending: list[str | None] = [None]

    def apply_now() -> None:
        if pending[0] is not None:
            try:
                root.after_cancel(pending[0])
            except Exception:
                pass
            pending[0] = None
        err = read_form()
        if err:
            toast(err, P["ERR"])
            return
        if running():
            RECONF.set()
        apply_view()
        toast("✓ Применено")

    def schedule_apply(*_a) -> None:
        if loading[0]:
            return
        if pending[0] is not None:
            try:
                root.after_cancel(pending[0])
            except Exception:
                pass
        pending[0] = root.after(450, apply_now)

    HINTS = {
        "Самый умный": "Полная сила Stockfish, глубокий анализ (~3 с), всегда ищет мат.",
        "Пуля": "Минимальное время на ход (~0.1 с). Для быстрых контролей.",
        "Блиц": "Быстро, но чуть глубже, чем в пуле (~0.5 с).",
        "Жертвы (бриллиантовые)": "Из лучших линий выбирает ход с жертвой материала, если оценка не падает.",
        "Атакующий": "Среди почти равных ходов предпочитает шахи и взятия.",
        "Человечный": "Ограниченная сила (Elo), мягкая вариативность выбора и паузы по позиции.",
        "Maia (быстрый)": "Maia с быстрыми ответами; Stockfish — только при мате или крупном выигрыше материала.",
        "Maia (человечный)": "Ходы как у человека (Maia). Stockfish — только при мате или крупном выигрыше материала.",
        "Слабее (по Elo)": "Ограничивает силу движка до заданного Elo — для тренировки.",
        "Свой": "Ручные параметры из «Настройки».",
    }
    HINTS["Maia (быстрый)"] += " Премувы — только ответные взятия."
    HINTS["Maia (человечный)"] += " Премувы — только ответные взятия."

    ADV_KEYS = ("elo", "skill", "multipv", "tol", "rand", "blunder", "analyse",
                "min", "max", "style", "full")

    def to_custom(*_a) -> None:
        if not loading[0] and v["mode"].get() != "Свой":
            v["mode"].set("Свой")

    def on_mode_var(*_a) -> None:
        mode_hint.config(text=HINTS.get(v["mode"].get(), ""))

    def on_mode(_e=None) -> None:
        name = v["mode"].get()
        if name in PRESETS:
            CONFIG["human_pacing"] = False
            CONFIG["use_maia"] = False
            CONFIG.update(PRESETS[name])
            CONFIG["mode"] = name
            if CONFIG.get("style") == "maia":
                CONFIG["use_maia"] = True
            fill_form()
        apply_now()

    mode_cb.bind("<<ComboboxSelected>>", on_mode, add="+")
    on_mode_var()
    for key in ADV_KEYS:
        v[key].trace_add("write", to_custom)
    v["mode"].trace_add("write", on_mode_var)
    for key, var in v.items():
        if key not in ("mode", "theme"):
            var.trace_add("write", schedule_apply)

    # ---------------------------------------------------------- диалог настроек
    dlg_ref: dict = {"w": None}

    def browse(var: tk.StringVar, title: str, types=None, parent=None) -> None:
        path = filedialog.askopenfilename(
            parent=parent or root, title=title,
            filetypes=types or [("Программа", "*.exe"), ("Все файлы", "*.*")],
        )
        if path:
            var.set(path)

    ted_ref: dict = {"w": None}

    def open_theme_editor() -> None:
        w0 = ted_ref["w"]
        if w0 is not None and w0.winfo_exists():
            w0.deiconify()
            w0.lift()
            return
        from tkinter import colorchooser
        raw = CONFIG.get("custom_theme") if isinstance(CONFIG.get("custom_theme"), dict) else {}
        ct = {**CUSTOM_DEFAULT, **raw}
        BG_, MUTED_ = P["BG"], P["MUTED"]
        w = tk.Toplevel(root)
        ted_ref["w"] = w
        w.title("Редактор темы")
        w.configure(bg=BG_)
        w.transient(root)
        w.resizable(False, False)
        pad = tk.Frame(w, bg=BG_)
        pad.pack(padx=22, pady=18)
        tv = {k: tk.StringVar(value=str(ct[k])) for k in CUSTOM_DEFAULT}

        top = tk.Frame(pad, bg=BG_)
        top.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        tk.Label(top, text="Взять за основу:", bg=BG_, fg=MUTED_, font=("Segoe UI", 9)).pack(side="left")
        src = tk.StringVar(value=THEME_ORDER[0])
        scb = combo(top, src, [t for t in THEME_ORDER if t != "Своя"], width=18)
        scb.pack(side="left", padx=8)

        def copy_from(_e=None) -> None:
            th = THEMES[src.get()]
            pl, g = th["pal"], th.get("gen")
            for key, pk in (("bg", "BG"), ("snow", "SNOW"), ("accent", "ACCENT"),
                            ("blue", "BLUE"), ("green", "GREEN"), ("red", "RED")):
                tv[key].set(pl[pk])
            tv["g1"].set(g["grad"][0] if g else pl["BG"])
            tv["g2"].set(g["grad"][-1] if g else pl["CARD"])
            tv["title"].set(th["tcol"])

        scb.bind("<<ComboboxSelected>>", copy_from, add="+")

        fields = [("Фон окна", "bg"), ("Текст", "snow"), ("Акцент", "accent"), ("Ссылки", "blue"),
                  ("Кнопка «Запустить»", "green"), ("Кнопка «Стоп»", "red"), ("Шапка сверху", "g1"),
                  ("Шапка снизу", "g2"), ("Заголовок", "title"), ("Цвет эффекта", "fxcol")]
        swatches: dict[str, tk.Label] = {}

        def upd(key: str) -> None:
            val = tv[key].get().strip()
            if _hex_ok(val) and key in swatches:
                try:
                    swatches[key].config(bg=val)
                except tk.TclError:
                    pass

        def pick(key: str) -> None:
            cur = tv[key].get().strip()
            res = colorchooser.askcolor(color=cur if _hex_ok(cur) else "#808080", parent=w, title="Цвет")
            if res and res[1]:
                tv[key].set(res[1])

        for i, (label, key) in enumerate(fields):
            rr_, cc_ = divmod(i, 2)
            cell = tk.Frame(pad, bg=BG_)
            cell.grid(row=1 + rr_, column=cc_, sticky="w", padx=(0, 26), pady=4)
            cap(cell, label).pack(anchor="w")
            line = tk.Frame(cell, bg=BG_)
            line.pack(anchor="w", pady=(3, 0))
            sw = tk.Label(line, width=4, cursor="hand2", bg=tv[key].get() if _hex_ok(tv[key].get()) else "#000000")
            sw.pack(side="left", ipady=3)
            sw.bind("<Button-1>", lambda e, k=key: pick(k))
            swatches[key] = sw
            ttk.Entry(line, textvariable=tv[key], width=10).pack(side="left", padx=(8, 0))
            tv[key].trace_add("write", lambda *a, k=key: upd(k))

        r2 = tk.Frame(pad, bg=BG_)
        r2.grid(row=6, column=0, columnspan=2, sticky="w", pady=(12, 0))
        cap(r2, "Эффект в шапке").grid(row=0, column=0, sticky="w")
        combo(r2, tv["fx"], FX_PRESETS, width=14).grid(row=1, column=0, sticky="w", pady=(3, 0))
        cap(r2, "Количество").grid(row=0, column=1, sticky="w", padx=(20, 0))
        ttk.Entry(r2, textvariable=tv["fxn"], width=7).grid(row=1, column=1, sticky="w", padx=(20, 0), pady=(3, 0))
        cap(r2, "Подпись в шапке").grid(row=0, column=2, sticky="w", padx=(20, 0))
        ttk.Entry(r2, textvariable=tv["sub"], width=26).grid(row=1, column=2, sticky="w", padx=(20, 0), pady=(3, 0))

        foot = tk.Frame(pad, bg=BG_)
        foot.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(18, 0))
        msg = tk.Label(foot, text="", bg=BG_, fg=P["LIVE"], font=("Segoe UI", 9, "bold"))
        msg.pack(side="left")

        def apply_custom() -> None:
            data: dict = {}
            for k in CUSTOM_DEFAULT:
                val = tv[k].get().strip()
                if k in CUSTOM_COLOR_KEYS and not _hex_ok(val):
                    msg.config(text=f"Цвет «{k}» должен быть вида #rrggbb", fg=P["ERR"])
                    return
                data[k] = val
            try:
                data["fxn"] = str(max(0, min(200, int(float(data["fxn"])))))
            except ValueError:
                msg.config(text="Количество — число 0–200", fg=P["ERR"])
                return
            if data["fx"] not in FX_PRESETS:
                data["fx"] = "Нет"
            CONFIG["custom_theme"] = data
            THEMES["Своя"] = build_custom_theme()
            set_theme("Своя")
            for k in swatches:
                upd(k)
            msg.config(text="✓ Тема применена", fg=P["LIVE"])

        def reset_custom() -> None:
            for k, val in CUSTOM_DEFAULT.items():
                tv[k].set(val)

        Btn(foot, "Применить", apply_custom, bg="GREEN", hover="GREEN_H", fg="#ffffff", padx=20, pady=7).pack(side="right")
        Btn(foot, "Сбросить", reset_custom, padx=14, pady=7, bold=False).pack(side="right", padx=(0, 8))
        w.protocol("WM_DELETE_WINDOW", w.destroy)
        w.update_idletasks()
        x = root.winfo_rootx() + max(0, (root.winfo_width() - w.winfo_width()) // 2)
        y = root.winfo_rooty() + 40
        w.geometry(f"+{x}+{y}")

    def open_settings() -> None:
        w = dlg_ref["w"]
        if w is not None and w.winfo_exists():
            w.deiconify()
            w.lift()
            return
        BG_, MUTED_, ACC_ = P["BG"], P["MUTED"], P["ACCENT"]
        w = tk.Toplevel(root)
        dlg_ref["w"] = w
        w.title("Настройки")
        w.configure(bg=BG_)
        w.transient(root)
        w.resizable(True, True)
        w.minsize(420, 280)
        outer = tk.Frame(w, bg=BG_)
        outer.pack(fill="both", expand=True)
        cv = tk.Canvas(outer, bg=BG_, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(outer, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        cv.pack(side="left", fill="both", expand=True)
        pad = tk.Frame(cv, bg=BG_, padx=22, pady=18)
        pad_id = cv.create_window((0, 0), window=pad, anchor="nw")
        pad.bind("<Configure>", lambda _e: cv.configure(scrollregion=cv.bbox("all")))
        cv.bind("<Configure>", lambda e: cv.itemconfigure(pad_id, width=e.width))  # содержимое тянется по ширине

        def _wheel(e) -> None:
            if pad.winfo_reqheight() > cv.winfo_height():
                cv.yview_scroll(int(-e.delta / 120), "units")

        cv.bind("<Enter>", lambda _e: cv.bind_all("<MouseWheel>", _wheel))
        cv.bind("<Leave>", lambda _e: cv.unbind_all("<MouseWheel>"))
        pad.columnconfigure(1, weight=1)
        r = [0]

        def section(text: str) -> None:
            tk.Label(pad, text=text, bg=BG_, fg=ACC_, font=("Segoe UI", 10, "bold")).grid(
                row=r[0], column=0, columnspan=3, sticky="w", pady=(0 if r[0] == 0 else 16, 6))
            r[0] += 1

        def path_row(label: str, key: str, title: str, types=None, extra=None) -> None:
            tk.Label(pad, text=label, bg=BG_, fg=MUTED_, font=("Segoe UI", 9)).grid(
                row=r[0], column=0, sticky="w", pady=3, padx=(0, 12))
            ttk.Entry(pad, textvariable=v[key], width=44).grid(row=r[0], column=1, sticky="ew", pady=3)
            cell = tk.Frame(pad, bg=BG_)
            cell.grid(row=r[0], column=2, padx=(8, 0))
            Btn(cell, "…", lambda: browse(v[key], title, types, w), padx=10, pady=4).pack(side="left")
            if extra:
                extra(cell)
            r[0] += 1

        section("ОФОРМЛЕНИЕ")
        th_row = tk.Frame(pad, bg=BG_)
        th_row.grid(row=r[0], column=0, columnspan=3, sticky="w")
        tcb = combo(th_row, v["theme"], THEME_ORDER, width=22)
        tcb.pack(side="left")
        tcb.bind("<<ComboboxSelected>>", lambda e: set_theme(v["theme"].get()), add="+")
        Btn(th_row, "Редактор темы…", open_theme_editor, padx=12, pady=5).pack(side="left", padx=(10, 0))
        tk.Label(th_row, text="  или клик по «◐ Тема» в шапке", bg=BG_, fg=MUTED_,
                 font=("Segoe UI", 9)).pack(side="left")
        r[0] += 1

        section("ДВИЖКИ И ПУТИ  ·  пусто = подберётся и скачается само")
        path_row("Stockfish", "stockfish", "stockfish.exe")
        path_row("lc0 / Maia", "maia", "lc0.exe / maia3-uci", [("Программа", "*.exe"), ("Все файлы", "*.*")])
        path_row("Веса Maia", "maia_weights", "maia-1500.pb.gz", [("Веса", "*.pb.gz *.gz"), ("Все файлы", "*.*")])
        path_row("Браузер", "browser", "chrome.exe или msedge.exe")

        section("ЦЕЙТНОТ И ПОЗИЦИЯ")
        lt = tk.Frame(pad, bg=BG_)
        lt.grid(row=r[0], column=0, columnspan=3, sticky="w")
        Toggle(lt, v["lowtime"], "Цейтнот: только премувы").grid(row=0, column=0, sticky="w", padx=(0, 16))
        tk.Label(lt, text="если на часах меньше, сек", bg=BG_, fg=MUTED_,
                 font=("Segoe UI", 9)).grid(row=0, column=1)
        ttk.Entry(lt, textvariable=v["lowtime_sec"], width=6).grid(row=0, column=2, padx=8)
        Toggle(lt, v["any_pos"], "Играть с любой позиции на доске").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        tk.Label(lt, text="Премувов подряд (1–3, цепочки — chess.com)", bg=BG_, fg=MUTED_,
                 font=("Segoe UI", 9)).grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Entry(lt, textvariable=v["pm_depth"], width=6).grid(row=2, column=2, padx=8, pady=(6, 0))
        r[0] += 1

        section("ЗВУК И ОТЧЁТЫ")
        path_row("Свой звук", "sndfile", "Звук бриллианта (wav/mp3)",
                 [("Аудио", "*.wav *.mp3"), ("Все файлы", "*.*")],
                 extra=lambda cell: Btn(cell, "▶", lambda: play_sound(v["sndfile"].get()),
                                        padx=10, pady=4).pack(side="left", padx=(4, 0)))
        path_row("Звук мата", "mfile", "Звук мата (wav/mp3)",
                 [("Аудио", "*.wav *.mp3"), ("Все файлы", "*.*")],
                 extra=lambda cell: Btn(cell, "▶", lambda: play_sound(v["mfile"].get(), "mate"),
                                        padx=10, pady=4).pack(side="left", padx=(4, 0)))
        tgl = tk.Frame(pad, bg=BG_)
        tgl.grid(row=r[0], column=0, columnspan=3, sticky="w", pady=(8, 0))
        Toggle(tgl, v["sound"], "Звук бриллианта").grid(row=0, column=0, sticky="w", padx=(0, 20), pady=2)
        Toggle(tgl, v["report"], "Авто-отчёт о партии").grid(row=0, column=1, sticky="w", pady=2)
        Toggle(tgl, v["center"], "Клик от центра доски").grid(row=1, column=0, sticky="w", padx=(0, 20), pady=2)
        Toggle(tgl, v["pacing"], "Человечный темп").grid(row=1, column=1, sticky="w", pady=2)
        Toggle(tgl, v["msound"], "Звук мата").grid(row=2, column=0, sticky="w", padx=(0, 20), pady=2)
        Toggle(tgl, v["pm_safe"], "Безопасные премувы").grid(row=2, column=1, sticky="w", pady=2)
        Toggle(tgl, v["badges"], "Значки у каждого хода").grid(row=3, column=0, sticky="w", padx=(0, 20), pady=2)
        r[0] += 1
        bf = tk.Frame(pad, bg=BG_)
        bf.grid(row=r[0], column=0, columnspan=3, sticky="w", pady=(6, 0))
        tk.Label(bf, text="Время анализа значка (дольше = надёжнее)", bg=BG_, fg=MUTED_,
                 font=("Segoe UI", 9)).pack(side="left")
        combo(bf, v["badge_acc"], [lab for lab, _t in BADGE_ACC], width=18).pack(side="left", padx=8)
        r[0] += 1
        rt = tk.Frame(pad, bg=BG_)
        rt.grid(row=r[0], column=0, columnspan=3, sticky="w", pady=(6, 0))
        tk.Label(rt, text="Время анализа отчёта, сек на ход", bg=BG_, fg=MUTED_,
                 font=("Segoe UI", 9)).pack(side="left")
        ttk.Entry(rt, textvariable=v["rtime"], width=6).pack(side="left", padx=8)
        r[0] += 1

        section("ПАРАМЕТРЫ ИГРЫ  ·  меняются при выборе режима")
        st = tk.Frame(pad, bg=BG_)
        st.grid(row=r[0], column=0, columnspan=3, sticky="w")
        cap(st, "Стиль").grid(row=0, column=0, sticky="w")
        combo(st, v["style"], list(STYLE_LABELS.values()), width=26).grid(row=1, column=0, sticky="w", pady=(3, 0))
        Toggle(st, v["full"], "Полная сила").grid(row=1, column=1, padx=(20, 0), sticky="w")
        r[0] += 1
        grid = tk.Frame(pad, bg=BG_)
        grid.grid(row=r[0], column=0, columnspan=3, sticky="w", pady=(10, 0))
        fields = [
            ("Анализ, сек", "analyse"), ("MultiPV", "multipv"), ("Допуск, сп", "tol"),
            ("Думать от, сек", "min"), ("Думать до, сек", "max"), ("Elo", "elo"),
            ("Skill 0–20", "skill"), ("Случайность, %", "rand"), ("Шанс зевка, %", "blunder"),
            ("Допуск Maia, сп", "maia_tol"), ("Точность, % (1–100)", "acc"),
        ]
        for i, (label, key) in enumerate(fields):
            cell = tk.Frame(grid, bg=BG_)
            cell.grid(row=i // 3, column=i % 3, sticky="w", padx=(0, 22), pady=4)
            cap(cell, label).pack(anchor="w")
            ttk.Entry(cell, textvariable=v[key], width=11).pack(anchor="w", pady=(3, 0))
        r[0] += 1

        foot = tk.Frame(pad, bg=BG_)
        foot.grid(row=r[0], column=0, columnspan=3, sticky="ew", pady=(18, 0))
        tk.Label(foot, text="Изменения применяются сами", bg=BG_, fg=MUTED_,
                 font=("Segoe UI", 9)).pack(side="left")

        def close() -> None:
            if pending[0] is not None:
                apply_now()
            w.destroy()

        Btn(foot, "Готово", close, bg="GREEN", hover="GREEN_H", fg="#ffffff", padx=22, pady=7).pack(side="right")

        def _unbind_wheel(_e=None) -> None:
            try:
                cv.unbind_all("<MouseWheel>")
            except tk.TclError:
                pass

        w.bind("<Destroy>", _unbind_wheel, add="+")
        w.protocol("WM_DELETE_WINDOW", close)
        w.update_idletasks()
        # стартовый размер — по содержимому, но не выше экрана; дальше окно тянется как угодно
        want_w = pad.winfo_reqwidth() + vsb.winfo_reqwidth()
        want_h = min(pad.winfo_reqheight(), int(w.winfo_screenheight() * 0.85) - 60)
        x = root.winfo_rootx() + max(0, (root.winfo_width() - want_w) // 2)
        y = max(0, root.winfo_rooty() + 30)
        w.geometry(f"{want_w}x{want_h}+{x}+{y}")

    # --------------------------------------------------------------- действия
    def on_open() -> None:
        if running():
            return
        err = read_form()
        if err:
            toast(err, P["ERR"])
            return
        STOP.clear()
        GO.clear()
        REPORT_REQ.clear()
        RECONF.clear()
        _last_state[0] = ""
        for k in ("color", "eval", "best", "mate", "moves", "opening"):
            lbl[k].config(text="—")
        set_evbar("—")
        log("Режим:", CONFIG["mode"], "|", "АВТОХОДЫ" if CONFIG["auto_play"] else "ТОЛЬКО ПОДСКАЗКИ")
        t = threading.Thread(target=worker, daemon=True)
        thread_ref["t"] = t
        t.start()
        main_btn.restyle("Стоп", "RED", "RED_H")
        main_btn.cmd = on_stop

    def on_go() -> None:
        GO.set()
        go_btn.pack_forget()

    def on_stop() -> None:
        STOP.set()
        main_btn.set_enabled(False)
        go_btn.pack_forget()
        set_state("Останавливаю…")

    main_btn.cmd = on_open
    go_btn.cmd = on_go
    report_btn.cmd = lambda: (REPORT_REQ.set(), append_log("Отчёт запрошен…"))

    # ----------------------------------------------------------------- отчёт
    def show_report(data: dict) -> None:
        RC = RC_LIGHT if THEMES[str(CONFIG["theme"])]["light"] else RC_DARK
        BG_, PANEL_, LINE_, SNOW_, MUTED_ = P["BG"], P["PANEL"], P["LINE"], P["SNOW"], P["MUTED"]
        win = tk.Toplevel(root)
        win.title("Отчёт о партии")
        win.configure(bg=BG_)
        win.geometry("860x780")
        head = ttk.Frame(win, padding=(14, 12, 14, 4))
        head.pack(fill="x")
        ours = "белыми" if data["ours"] == "w" else "чёрными"
        ttk.Label(head, text=f"Результат: {data['result']}   (ты играл {ours})",
                  style="Value.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(head, text="Белые", foreground=MUTED_).grid(row=1, column=1, padx=24)
        ttk.Label(head, text="Чёрные", foreground=MUTED_).grid(row=1, column=2, padx=24)
        ttk.Label(head, text="Точность").grid(row=2, column=0, sticky="w")
        for col, side in ((1, "w"), (2, "b")):
            a = data["acc"][side]
            ttk.Label(head, text="—" if a is None else f"{a:.1f}%", style="Value.TLabel").grid(row=2, column=col)
        rr = 2
        for key in LABEL_ORDER:
            rr += 1
            ttk.Label(head, text=LABELS[key], foreground=RC[key]).grid(row=rr, column=0, sticky="w", padx=(0, 30))
            for col, side in ((1, "w"), (2, "b")):
                ttk.Label(head, text=str(data["counts"][side][key])).grid(row=rr, column=col)

        W, H = 820, 130
        cv = tk.Canvas(win, width=W, height=H, bg=PANEL_, highlightthickness=0)
        cv.pack(padx=14, pady=6)
        ev = data["evals"]
        n = len(ev)
        mid = H / 2

        def px(i: int) -> float:
            return 10 + i * (W - 20) / max(1, n - 1)

        def py(cp: float) -> float:
            return mid - max(-600, min(600, cp)) / 600 * (H / 2 - 8)

        cv.create_line(10, mid, W - 10, mid, fill=LINE_)
        pts: list[float] = []
        for i, cp in enumerate(ev):
            pts += [px(i), py(cp)]
        if len(pts) >= 4:
            cv.create_line(*pts, fill=SNOW_, width=2)
        for i, row in enumerate(data["rows"]):
            if row["key"] in ("brilliant", "mistake", "blunder"):
                x, y = px(i + 1), py(ev[i + 1])
                cv.create_oval(x - 4, y - 4, x + 4, y + 4, fill=RC[row["key"]], outline="")

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=14)
        cols = ("n", "side", "san", "label", "eval", "best")
        tree = ttk.Treeview(frame, columns=cols, show="headings", height=12)
        for c, t, wd in (("n", "№", 50), ("side", "Цвет", 70), ("san", "Ход", 90),
                         ("label", "Оценка хода", 150), ("eval", "Позиция", 90),
                         ("best", "Лучше было", 130)):
            tree.heading(c, text=t)
            tree.column(c, width=wd, anchor="w")
        for key, color in RC.items():
            tree.tag_configure(key, foreground=color)
        for row in data["rows"]:
            tree.insert("", "end", tags=(row["key"],), values=(
                row["n"], "бел" if row["side"] == "w" else "чёр",
                row["san"], row["label"], row["eval"], row["best"]))
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        if data["pgn"]:
            tk.Label(win, text=f"PGN сохранён: {data['pgn']}", bg=BG_, fg=MUTED_,
                     font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(6, 0))
        Btn(win, "Закрыть", win.destroy, padx=22, pady=7).pack(pady=10)

    # ------------------------------------------------------ очередь из воркера
    def pump() -> None:
        try:
            while True:
                item = UI.get_nowait()
                kind = item[0]
                payload = item[1] if len(item) > 1 else ""
                if kind == "log":
                    append_log(payload)
                elif kind == "report":
                    show_report(payload)
                elif kind == "autostarted":
                    go_btn.pack_forget()
                elif kind in ("fen", "pgn"):
                    ui_state[kind] = payload
                elif kind in lbl:
                    lbl[kind].config(text=payload)
                    if kind == "eval":
                        set_evbar(payload)
                elif kind == "ready":
                    if not CONFIG.get("auto_start", True):
                        go_btn.pack(side="left", padx=(8, 0), before=toast_lbl)
                elif kind == "stopped":
                    go_btn.pack_forget()
                    main_btn.restyle("Запустить", "GREEN", "GREEN_H")
                    main_btn.cmd = on_open
                    main_btn.set_enabled(True)
                    lbl["state"].config(text="Остановлено")
                    _last_state[0] = ""
        except queue.Empty:
            pass
        except Exception as exc:  # noqa: BLE001
            append_log(f"Ошибка интерфейса: {exc}")
        root.after(100, pump)

    # --------------------------------------------------------------- анимация
    t0 = time.time()

    def dot_color() -> str:
        if not running():
            return P["MUTED"]
        s = lbl["state"].cget("text")
        if s.startswith("Жду"):
            return P["ACCENT"]
        if s.startswith(("Откр", "Пров", "Готов", "Остан", "Мен")):
            return P["BLUE"]
        return P["LIVE"]

    def tick() -> None:
        try:
            if root.state() != "iconic":
                t = time.time() - t0
                W = hdr.winfo_width()
                if W < 50:
                    W = 700
                fn = scene_state["tick"]
                if fn is not None and scene_state["ns"] and not CONFIG.get("compact"):
                    try:
                        fn(t, W, scene_state["ns"])
                    except tk.TclError:
                        pass
                rad = 4 + (1.8 * (0.5 + 0.5 * math.sin(t * 4)) if running() else 0)
                dot.coords(dot_id, 8 - rad, 8 - rad, 8 + rad, 8 + rad)
                dot.itemconfig(dot_id, fill=dot_color())
            root.after(33, tick)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ закрытие
    def on_close() -> None:
        try:
            save_settings()
        except Exception:
            pass
        STOP.set()
        QUIT.set()
        deadline = time.time() + 8

        def wait_then_exit() -> None:
            if running() and time.time() < deadline:
                root.after(150, wait_then_exit)
            else:
                root.destroy()

        wait_then_exit()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.update_idletasks()
    wreq, hreq = max(root.winfo_reqwidth(), 700), root.winfo_reqheight()
    x = max(0, (root.winfo_screenwidth() - wreq) // 2)
    y = max(0, (root.winfo_screenheight() - hreq) // 3)
    root.geometry(f"+{x}+{y}")

    try:
        root.attributes("-alpha", 0.0)

        def fade_in(a: float = 0.0) -> None:
            a = min(1.0, a + 0.08)
            try:
                root.attributes("-alpha", a)
                if a < 1.0:
                    root.after(18, lambda: fade_in(a))
            except tk.TclError:
                pass

        root.after(60, fade_in)
    except tk.TclError:
        pass

    show_tab(str(CONFIG.get("last_tab") or "modules"))
    apply_view()
    pump()
    tick()
    set_state("Готов. Выбери режим и нажми «Запустить»")
    root.mainloop()


if __name__ == "__main__":
    if _relaunch_windowless():
        sys.exit(0)
    _hide_own_console()
    run_gui()
