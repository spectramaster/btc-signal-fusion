#!/usr/bin/env python3
"""
BTC Signal Fusion — TUI Dashboard

Terminal-based signal monitor for headless Linux servers.
Run via: python tui.py
Exit:    Ctrl+C

Features:
  - Live-updating fusion gauge + layer scores
  - Per-indicator breakdown with signal coloring
  - Spark-style mini charts for time series
  - Data source health status
  - Auto-refresh with configurable interval
  - Compact and wide layout modes (auto-detect terminal width)
  - Multi-language support (set LANGUAGE=zh in .env)
  - Settings menu (press 'm' to open)
"""
import asyncio
import sys
import os
import signal
import argparse
import tty
import termios
import time
from datetime import datetime, timezone
import unicodedata

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.text import Text
from rich.live import Live
from rich.columns import Columns
from rich.align import Align
from rich import box

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import settings, save_setting
from i18n import init as i18n_init, t, get_language
from signals.engine import SignalEngine
from signals.models import SignalType, ConfidenceLevel, FusionResult

console = Console()

# ── Spark Charts ──
SPARK_CHARS = "▁▂▃▄▅▆▇█"

# ── CJK Display Width Helpers ──

def _display_width(s: str) -> int:
    """Calculate terminal display width of a string (CJK chars = 2 columns)."""
    w = 0
    for ch in s:
        eaw = unicodedata.east_asian_width(ch)
        w += 2 if eaw in ("W", "F") else 1
    return w


def _pad_right(s: str, width: int) -> str:
    """Left-align string, padding right to target display width."""
    return s + " " * max(0, width - _display_width(s))


def _pad_left(s: str, width: int) -> str:
    """Right-align string, padding left to target display width."""
    return " " * max(0, width - _display_width(s)) + s


# ── Available languages ──
_LANGUAGES = ["en", "zh"]


def spark_line(values: list[float], width: int = 20) -> str:
    """Generate a sparkline string from a list of values."""
    if not values:
        return "─" * width
    # Sample down to width
    if len(values) > width:
        step = len(values) / width
        values = [values[int(i * step)] for i in range(width)]
    mn, mx = min(values), max(values)
    rng = mx - mn if mx != mn else 1
    return "".join(SPARK_CHARS[min(7, int((v - mn) / rng * 7))] for v in values)


def signal_color(sig: SignalType) -> str:
    """Map signal to Rich color name."""
    return {"bullish": "green", "bearish": "red", "neutral": "yellow"}[sig.value]


def signal_icon(sig: SignalType) -> str:
    return {"bullish": "▲", "bearish": "▼", "neutral": "●"}[sig.value]


def confidence_style(conf: ConfidenceLevel) -> str:
    return {"high": "bold green", "medium": "yellow", "low": "dim red"}[conf.value]


def gauge_bar(score: float, width: int = 30) -> Text:
    """Horizontal gauge bar with color gradient."""
    filled = int(score / 100 * width)
    text = Text()
    for i in range(width):
        if i < filled:
            if score >= 60:
                text.append("█", style="green")
            elif score <= 40:
                text.append("█", style="red")
            else:
                text.append("█", style="yellow")
        else:
            text.append("░", style="dim")
    return text


def format_value(val, fmt=".3f", suffix="") -> str:
    if val is None:
        return t("tui.na")
    if isinstance(val, float):
        return f"{val:{fmt}}{suffix}"
    return f"{val}{suffix}"


# Status text constants — used for both display and style matching
_STATUS_PLAN_LIMITED = "plan_limited"
_STATUS_GEO_BLOCKED = "geo_blocked"
_STATUS_NOT_IMPLEMENTED = "not_implemented"

def _status_display(status_key: str) -> str:
    """Get translated display text for a status key."""
    return {
        _STATUS_PLAN_LIMITED: t("tui.status_text.plan_limited"),
        _STATUS_GEO_BLOCKED: t("tui.status_text.geo_blocked"),
        _STATUS_NOT_IMPLEMENTED: t("tui.status_text.not_implemented"),
    }.get(status_key, status_key)


# ═══════════════════════════════════════════════════
#  ASYNC KEYBOARD INPUT
# ═══════════════════════════════════════════════════

class KeyReader:
    """Non-blocking async keyboard reader using termios cbreak mode."""

    def __init__(self):
        self._queue: asyncio.Queue = None
        self._old_settings = None
        self._active = False

    def start(self, loop: asyncio.AbstractEventLoop):
        if not sys.stdin.isatty():
            return
        self._queue = asyncio.Queue()
        self._old_settings = termios.tcgetattr(sys.stdin)
        tty.setcbreak(sys.stdin.fileno())
        loop.add_reader(sys.stdin.fileno(), self._on_input)
        self._active = True

    def stop(self, loop: asyncio.AbstractEventLoop):
        if not self._active:
            return
        try:
            loop.remove_reader(sys.stdin.fileno())
        except Exception:
            pass
        if self._old_settings:
            try:
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self._old_settings)
            except Exception:
                pass
        self._active = False

    def _on_input(self):
        try:
            ch = sys.stdin.read(1)
            if self._queue:
                self._queue.put_nowait(ch)
        except Exception:
            pass

    async def get_key(self, timeout: float = 0.2):
        """Wait for a keypress with timeout. Returns None on timeout."""
        if not self._active or not self._queue:
            await asyncio.sleep(timeout)
            return None
        try:
            return await asyncio.wait_for(self._queue.get(), timeout)
        except asyncio.TimeoutError:
            return None


# ═══════════════════════════════════════════════════
#  MENU SYSTEM
# ═══════════════════════════════════════════════════

class MenuPage:
    """Menu page constants."""
    MAIN = "main"
    WEIGHTS = "weights"
    THRESHOLDS = "thresholds"
    REFRESH = "refresh"


class MenuState:
    """Extensible settings menu state with sub-page navigation."""

    def __init__(self, interval: int = 60):
        self.active = False
        self.page: str = MenuPage.MAIN
        self.selected: int = 0          # 0 = nothing, 1-N = item index
        self.interval: int = interval   # TUI refresh interval (mutable)
        self.flash_message = ""
        self.flash_until = 0.0

    def close(self):
        self.active = False
        self.page = MenuPage.MAIN
        self.selected = 0
        self.flash_message = ""

    def open(self):
        self.active = True
        self.page = MenuPage.MAIN
        self.selected = 0

    def go_back(self):
        """ESC: sub-page → main, main → close."""
        if self.page != MenuPage.MAIN:
            self.page = MenuPage.MAIN
            self.selected = 0
        else:
            self.close()

    def enter_page(self, page: str):
        self.page = page
        self.selected = 0

    def set_flash(self, msg: str, duration: float = 2.0):
        self.flash_message = msg
        self.flash_until = time.monotonic() + duration

    def get_flash(self) -> str:
        if self.flash_message and time.monotonic() < self.flash_until:
            return self.flash_message
        self.flash_message = ""
        return ""


# ── Settings mutation helpers ──

_WEIGHT_KEYS = ["weight_onchain", "weight_derivatives", "weight_macro"]


def _toggle_language(menu: MenuState):
    """Cycle language en→zh→en and persist."""
    cur = get_language()
    idx = _LANGUAGES.index(cur) if cur in _LANGUAGES else 0
    new_lang = _LANGUAGES[(idx + 1) % len(_LANGUAGES)]
    i18n_init(new_lang)
    save_setting("language", new_lang)
    lang_display = t(f"menu.language.{new_lang}")
    menu.set_flash(t("menu.language.saved", lang=lang_display))


def _adjust_weight(index: int, delta: float, menu: MenuState):
    """Adjust weight for layer index (1-3) with proportional normalization."""
    target = index - 1  # 0-based
    current = [getattr(settings, k) for k in _WEIGHT_KEYS]

    new_val = current[target] + delta
    if new_val < 0.05 or new_val > 0.90:
        menu.set_flash(t("menu.weights.limit"))
        return

    current[target] = new_val

    # Proportionally redistribute remaining weight
    others_sum = sum(current[i] for i in range(3) if i != target)
    remaining = 1.0 - new_val

    if others_sum > 0:
        for i in range(3):
            if i != target:
                current[i] = max(0.05, current[i] * remaining / others_sum)

    # Fix floating point: round and assign remainder to target
    current = [round(c, 2) for c in current]
    diff = round(1.0 - sum(current), 2)
    current[target] = round(current[target] + diff, 2)

    # Apply in-memory and persist
    for k, v in zip(_WEIGHT_KEYS, current):
        setattr(settings, k, v)
        save_setting(k, str(v))

    menu.set_flash(t("menu.weights.saved"))


def _adjust_threshold(index: int, delta: float, menu: MenuState):
    """Adjust threshold (1=bullish, 2=bearish) with validation."""
    if index == 1:
        new_val = settings.bullish_threshold + delta
        if new_val <= settings.bearish_threshold:
            menu.set_flash(t("menu.thresholds.error_bull_gt_bear"))
            return
        if new_val < 0 or new_val > 100:
            menu.set_flash(t("menu.thresholds.limit"))
            return
        settings.bullish_threshold = new_val
        save_setting("bullish_threshold", str(new_val))
    else:
        new_val = settings.bearish_threshold + delta
        if new_val >= settings.bullish_threshold:
            menu.set_flash(t("menu.thresholds.error_bull_gt_bear"))
            return
        if new_val < 0 or new_val > 100:
            menu.set_flash(t("menu.thresholds.limit"))
            return
        settings.bearish_threshold = new_val
        save_setting("bearish_threshold", str(new_val))

    menu.set_flash(t("menu.thresholds.saved"))


# ── Key dispatch ──

def handle_menu_key(key: str, menu: MenuState) -> bool:
    """Handle a keypress. Returns True if display needs re-rendering."""
    if not menu.active:
        if key in ("m", "M"):
            menu.open()
            return True
        return False

    # ESC or m always navigates back / closes
    if key == "\x1b":
        menu.go_back()
        return True
    if key in ("m", "M"):
        menu.close()
        return True

    # Dispatch to page handler
    handler = {
        MenuPage.MAIN: _handle_main_page,
        MenuPage.WEIGHTS: _handle_weights_page,
        MenuPage.THRESHOLDS: _handle_thresholds_page,
        MenuPage.REFRESH: _handle_refresh_page,
    }.get(menu.page)
    return handler(key, menu) if handler else False


def _handle_main_page(key: str, menu: MenuState) -> bool:
    if key == "1":
        _toggle_language(menu)
        return True
    elif key == "2":
        menu.enter_page(MenuPage.WEIGHTS)
        return True
    elif key == "3":
        menu.enter_page(MenuPage.THRESHOLDS)
        return True
    elif key == "4":
        menu.enter_page(MenuPage.REFRESH)
        return True
    return False


def _handle_weights_page(key: str, menu: MenuState) -> bool:
    if key in ("1", "2", "3"):
        menu.selected = int(key)
        return True
    elif key in ("+", "=") and menu.selected > 0:
        _adjust_weight(menu.selected, +0.05, menu)
        return True
    elif key in ("-", "_") and menu.selected > 0:
        _adjust_weight(menu.selected, -0.05, menu)
        return True
    return False


def _handle_thresholds_page(key: str, menu: MenuState) -> bool:
    if key in ("1", "2"):
        menu.selected = int(key)
        return True
    elif key in ("+", "=") and menu.selected > 0:
        _adjust_threshold(menu.selected, +5.0, menu)
        return True
    elif key in ("-", "_") and menu.selected > 0:
        _adjust_threshold(menu.selected, -5.0, menu)
        return True
    return False


def _handle_refresh_page(key: str, menu: MenuState) -> bool:
    if key in ("+", "="):
        menu.interval = min(600, menu.interval + 10)
        menu.set_flash(t("menu.refresh.saved", interval=menu.interval))
        return True
    elif key in ("-", "_"):
        menu.interval = max(10, menu.interval - 10)
        menu.set_flash(t("menu.refresh.saved", interval=menu.interval))
        return True
    return False


# ── Menu rendering ──

def _weight_bar(value: float, width: int = 10) -> str:
    """Visual bar for weight value (0.0 - 1.0)."""
    filled = int(value * width)
    return "█" * filled + "░" * (width - filled)


def _append_flash_and_footer(content: Text, menu: MenuState, footer_key: str):
    """Append flash message (if any) and footer text to content."""
    flash = menu.get_flash()
    if flash:
        content.append(f"\n  ✓ {flash}\n", style="bold green")
    else:
        content.append("\n")
    content.append(f"\n  {footer_key}\n", style="dim")


def _build_main_menu_content(menu: MenuState) -> Text:
    content = Text()
    content.append("\n")

    # [1] Language
    cur_lang = get_language()
    lang_display = t(f"menu.language.{cur_lang}")
    content.append("  [1]  ", style="bold cyan")
    content.append(f"{_pad_right(t('menu.language'), 14)}", style="bold")
    content.append(f"{lang_display}\n", style="green")

    # [2] Weights
    w = f"{settings.weight_onchain:.2f} / {settings.weight_derivatives:.2f} / {settings.weight_macro:.2f}"
    content.append("  [2]  ", style="bold cyan")
    content.append(f"{_pad_right(t('menu.weights'), 14)}", style="bold")
    content.append(f"{w}\n", style="green")

    # [3] Thresholds
    th = f"Bull \u2265{settings.bullish_threshold:.0f}  Bear \u2264{settings.bearish_threshold:.0f}"
    content.append("  [3]  ", style="bold cyan")
    content.append(f"{_pad_right(t('menu.thresholds'), 14)}", style="bold")
    content.append(f"{th}\n", style="green")

    # [4] Refresh
    content.append("  [4]  ", style="bold cyan")
    content.append(f"{_pad_right(t('menu.refresh'), 14)}", style="bold")
    content.append(f"{menu.interval}s\n", style="green")

    _append_flash_and_footer(content, menu, t("menu.close"))
    return content


def _build_weights_menu_content(menu: MenuState) -> Text:
    content = Text()
    content.append("\n")

    weights = [
        (f"L1 {t('menu.weights.onchain')}", settings.weight_onchain),
        (f"L2 {t('menu.weights.derivatives')}", settings.weight_derivatives),
        (f"L3 {t('menu.weights.macro')}", settings.weight_macro),
    ]

    for i, (label, val) in enumerate(weights, 1):
        sel = "\u25b6" if menu.selected == i else " "
        style = "bold cyan" if menu.selected == i else "cyan"
        content.append(f"  {sel}[{i}] ", style=style)
        content.append(f"{_pad_right(label, 18)}", style="bold" if menu.selected == i else "")
        content.append(f" {_weight_bar(val)} ", style="green")
        content.append(f" {val:.2f}\n", style="bold green")

    content.append(f"\n  {t('menu.weights.hint')}\n", style="dim")
    content.append(f"  {t('menu.weights.normalize_note')}\n", style="dim")
    _append_flash_and_footer(content, menu, t("menu.back"))
    return content


def _build_thresholds_menu_content(menu: MenuState) -> Text:
    content = Text()
    content.append("\n")

    items = [
        (t("menu.thresholds.bullish"), f"\u2265 {settings.bullish_threshold:.1f}"),
        (t("menu.thresholds.bearish"), f"\u2264 {settings.bearish_threshold:.1f}"),
    ]

    for i, (label, val) in enumerate(items, 1):
        sel = "\u25b6" if menu.selected == i else " "
        style = "bold cyan" if menu.selected == i else "cyan"
        content.append(f"  {sel}[{i}] ", style=style)
        content.append(f"{_pad_right(label, 12)}", style="bold" if menu.selected == i else "")
        content.append(f" {val}\n", style="bold green")

    content.append(f"\n  {t('menu.thresholds.hint')}\n", style="dim")
    _append_flash_and_footer(content, menu, t("menu.back"))
    return content


def _build_refresh_menu_content(menu: MenuState) -> Text:
    content = Text()
    content.append("\n")
    content.append(f"  {menu.interval}s\n", style="bold green")
    content.append(f"\n  {t('menu.refresh.hint')}\n", style="dim")
    _append_flash_and_footer(content, menu, t("menu.back"))
    return content


def build_menu_panel(menu: MenuState) -> Panel:
    """Render the settings menu as a Rich Panel."""
    builders = {
        MenuPage.MAIN: _build_main_menu_content,
        MenuPage.WEIGHTS: _build_weights_menu_content,
        MenuPage.THRESHOLDS: _build_thresholds_menu_content,
        MenuPage.REFRESH: _build_refresh_menu_content,
    }
    content = builders.get(menu.page, _build_main_menu_content)(menu)

    titles = {
        MenuPage.MAIN: t("menu.title"),
        MenuPage.WEIGHTS: t("menu.weights.title"),
        MenuPage.THRESHOLDS: t("menu.thresholds.title"),
        MenuPage.REFRESH: t("menu.refresh.title"),
    }
    title = titles.get(menu.page, t("menu.title"))

    return Panel(
        Align.center(content),
        title=f"[bold]\u2699 {title}[/bold]",
        box=box.DOUBLE,
        border_style="cyan",
        padding=(1, 4),
    )


# ═══════════════════════════════════════════════════
#  LAYOUT BUILDERS
# ═══════════════════════════════════════════════════

def build_header(result: FusionResult) -> Panel:
    """Top banner with fusion score and BTC price."""
    sig = result.fusion_signal
    conf = result.confidence
    score = result.fusion_score

    # Title line
    title = Text()
    title.append("₿ ", style="bold cyan")
    title.append(t("tui.header.signal_fusion"), style="bold white")
    title.append("  │  ", style="dim")
    title.append(f"${result.btc_price:,.0f}" if result.btc_price else t("tui.na"), style="bold white")
    title.append("  │  ", style="dim")
    # Hide directional icon when all data is simulated
    all_simulated = not result.data_sources or result.data_sources == ["simulated"]
    fusion_icon = "─" if all_simulated else signal_icon(sig)
    title.append(f"{fusion_icon} {t(f'signal.{sig.value}').upper()} ", style=f"bold {signal_color(sig)}")
    title.append(f"({score:.0f}/100)", style=signal_color(sig))
    title.append("  │  ", style="dim")
    title.append(f"{t('tui.header.conf')}: {t(f'confidence.{conf.value}')}", style=confidence_style(conf))
    title.append("  │  ", style="dim")

    sources = result.data_sources or ["simulated"]
    stale = result.stale_sources or []
    for s in sources:
        title.append(f" {s}✓", style="green")
    for s in stale:
        title.append(f" {s}~", style="dim yellow")

    title.append("  │  ", style="dim")
    title.append(result.timestamp.strftime("%H:%M:%S UTC"), style="dim cyan")

    return Panel(title, box=box.HEAVY, style="cyan", padding=(0, 1))


def build_fusion_gauge(result: FusionResult) -> Panel:
    """Fusion gauge with layer sub-bars."""
    content = Text()

    # Main gauge
    content.append(f"  {_pad_left(t('tui.gauge.fusion'), 10)}  ", style="bold")
    content.append_text(gauge_bar(result.fusion_score, 40))
    content.append(f"  {result.fusion_score:.0f}", style=f"bold {signal_color(result.fusion_signal)}")
    content.append("\n\n")

    # Layer sub-bars
    layer_labels = {
        "onchain": t("tui.gauge.l1_chain"),
        "derivatives": t("tui.gauge.l2_deriv"),
        "macro": t("tui.gauge.l3_macro"),
    }
    layer_colors_map = {"onchain": "cyan", "derivatives": "magenta", "macro": "yellow"}

    for layer in result.layers:
        label = layer_labels.get(layer.layer, layer.layer)
        color = layer_colors_map.get(layer.layer, "white")
        content.append(f"  {_pad_left(label, 10)}  ", style=f"bold {color}")
        content.append_text(gauge_bar(layer.score, 40))
        content.append(f"  {layer.score:.0f} ", style=f"bold {signal_color(layer.signal)}")
        layer_icon = "─" if layer.source == "simulated" else signal_icon(layer.signal)
        content.append(f"{layer_icon}", style=signal_color(layer.signal))
        content.append("\n")

    return Panel(content, title=f"[bold]{t('tui.gauge.title')}[/bold]", box=box.ROUNDED, border_style="cyan", padding=(0, 1))


def build_indicators_table(result: FusionResult, raw_data: dict) -> Panel:
    """All indicators in a single table."""
    onchain = raw_data.get("onchain", {})
    onchain_plan_limited = bool(onchain.get("plan_limited", False)) and ("onchain" in (result.stale_sources or []))
    limited_onchain_keys = {"sth_sopr", "exchange_netflow", "accumulation_score"}

    table = Table(
        box=box.SIMPLE_HEAVY,
        show_header=True,
        header_style="bold",
        padding=(0, 1),
        expand=True,
    )
    table.add_column(t("tui.indicators.col_layer"), style="dim", width=7)
    table.add_column(t("tui.indicators.col_indicator"), width=24)
    table.add_column(t("tui.indicators.col_value"), justify="right", width=12)
    table.add_column(t("tui.indicators.col_signal"), justify="center", width=8)
    table.add_column(t("tui.indicators.col_weight"), justify="right", width=4, style="dim")
    table.add_column(t("tui.indicators.col_note"), style="dim", max_width=35)

    layer_styles = {"onchain": "cyan", "derivatives": "magenta", "macro": "yellow"}

    for layer in result.layers:
        lcolor = layer_styles.get(layer.layer, "white")
        for i, ind in enumerate(layer.indicators):
            layer_label = f"[{lcolor}]L{['1','2','3'][['onchain','derivatives','macro'].index(layer.layer)] if layer.layer in ['onchain','derivatives','macro'] else '?'}[/{lcolor}]" if i == 0 else ""
            sig_style = signal_color(ind.signal)
            value_text = format_value(ind.value)
            ind_icon = "─" if layer.source == "simulated" else signal_icon(ind.signal)
            signal_text = f"[{sig_style}]{ind_icon} {t(f'signal.{ind.signal.value}')}[/{sig_style}]"
            note_text = ind.description[:35] if ind.description else ""
            if layer.layer == "onchain" and onchain_plan_limited and ind.key in limited_onchain_keys:
                value_text = t("tui.status_text.plan_limited")
                limited_label = t('tui.status_text.warning_limited').replace('⚠ ', '')
                signal_text = f"[yellow]─ {limited_label}[/yellow]"
                note_text = t("tui.status_text.cq_authority_limited")
            table.add_row(
                layer_label,
                ind.name,
                value_text,
                signal_text,
                f"{ind.weight:.1f}",
                note_text,
            )
        # Separator between layers
        if layer != result.layers[-1]:
            table.add_row("", "─" * 20, "─" * 10, "─" * 6, "─" * 3, "─" * 20, style="dim")

    return Panel(table, title=f"[bold]{t('tui.indicators.title')}[/bold]", box=box.ROUNDED, border_style="blue", padding=(0, 0))


def build_key_metrics(result: FusionResult, raw_data: dict) -> Panel:
    """Key metrics grid."""
    onchain = raw_data.get("onchain", {})
    onchain_plan_limited = bool(onchain.get("plan_limited", False))
    onchain_not_implemented = bool(onchain.get("not_implemented", False))
    onchain_stale = "onchain" in (result.stale_sources or [])
    derivs = raw_data.get("derivatives", {})
    coinglass_plan_limited = bool(derivs.get("coinglass_plan_limited", False))
    binance_restricted = bool(derivs.get("binance_restricted", False))
    deriv_reason_codes = derivs.get("reason_codes", []) if isinstance(derivs.get("reason_codes"), list) else []

    # Build metric values with status tracking
    sth_val = format_value(result.sth_sopr)
    sth_status = None
    netflow_val = format_value(result.exchange_netflow, ".0f", " BTC")
    netflow_status = None
    accum_val = format_value(result.accumulation_score)
    accum_status = None
    if onchain_plan_limited and onchain_stale:
        if result.sth_sopr is not None:
            sth_val = _status_display(_STATUS_PLAN_LIMITED)
            sth_status = _STATUS_PLAN_LIMITED
        if result.exchange_netflow is not None:
            netflow_val = _status_display(_STATUS_PLAN_LIMITED)
            netflow_status = _STATUS_PLAN_LIMITED
        if result.accumulation_score is not None:
            accum_val = _status_display(_STATUS_PLAN_LIMITED)
            accum_status = _STATUS_PLAN_LIMITED

    funding_val = format_value(result.funding_rate, ".5f")
    funding_status = None
    oi_val = format_value(result.open_interest, ".1f", "B")
    oi_status = None
    ls_val = format_value(result.long_short_ratio, ".2f")
    ls_status = None

    cme_basis_status = _STATUS_NOT_IMPLEMENTED if result.cme_basis is None else None
    cme_basis_val = _status_display(_STATUS_NOT_IMPLEMENTED) if result.cme_basis is None else format_value(result.cme_basis, ".2f", "%")
    ssr_status = _STATUS_NOT_IMPLEMENTED if result.ssr is None else None
    ssr_val = _status_display(_STATUS_NOT_IMPLEMENTED) if result.ssr is None else format_value(result.ssr, ".1f")

    if result.funding_rate is None:
        if binance_restricted:
            funding_val = _status_display(_STATUS_GEO_BLOCKED)
            funding_status = _STATUS_GEO_BLOCKED
        elif coinglass_plan_limited:
            funding_val = _status_display(_STATUS_PLAN_LIMITED)
            funding_status = _STATUS_PLAN_LIMITED
    if result.open_interest is None:
        if binance_restricted:
            oi_val = _status_display(_STATUS_GEO_BLOCKED)
            oi_status = _STATUS_GEO_BLOCKED
        elif coinglass_plan_limited:
            oi_val = _status_display(_STATUS_PLAN_LIMITED)
            oi_status = _STATUS_PLAN_LIMITED
    if result.long_short_ratio is None:
        if binance_restricted:
            ls_val = _status_display(_STATUS_GEO_BLOCKED)
            ls_status = _STATUS_GEO_BLOCKED
        elif coinglass_plan_limited:
            ls_val = _status_display(_STATUS_PLAN_LIMITED)
            ls_status = _STATUS_PLAN_LIMITED

    metrics = [
        (t("tui.metrics.sth_sopr"), sth_val, result.sth_sopr is not None and result.sth_sopr > 1, sth_status),
        (t("tui.metrics.ex_netflow"), netflow_val, result.exchange_netflow is not None and result.exchange_netflow < 0, netflow_status),
        (t("tui.metrics.accum_score"), accum_val, result.accumulation_score is not None and result.accumulation_score > 0.65, accum_status),
        (t("tui.metrics.funding"), funding_val, result.funding_rate is not None and abs(result.funding_rate) < 0.01, funding_status),
        (t("tui.metrics.oi"), oi_val, None, oi_status),
        (t("tui.metrics.pc_ratio"), format_value(result.put_call_ratio), result.put_call_ratio is not None and result.put_call_ratio < 0.45, None),
        (t("tui.metrics.cme_basis"), cme_basis_val, result.cme_basis is not None and result.cme_basis > 3, cme_basis_status),
        (t("tui.metrics.max_pain"), f"${result.max_pain/1000:.0f}k" if result.max_pain else t("tui.na"), None, None),
        (t("tui.metrics.dvol"), format_value(result.dvol, ".1f"), None, None),
        (t("tui.metrics.fg"), str(result.fear_greed) if result.fear_greed else t("tui.na"), result.fear_greed is not None and result.fear_greed < 30, None),
        (t("tui.metrics.ssr"), ssr_val, result.ssr is not None and result.ssr < 8, ssr_status),
        (t("tui.metrics.ls_ratio"), ls_val, None, ls_status),
    ]

    content = Text()
    for i, (name, val, is_bullish, status) in enumerate(metrics):
        if status is not None:
            style = "yellow"
        elif is_bullish is True:
            style = "green"
        elif is_bullish is False:
            style = "red"
        else:
            style = "white"

        content.append(f"  {_pad_left(name, 12)}: ", style="dim")
        content.append(_pad_right(val, 14), style=style)
        if (i + 1) % 2 == 0:
            content.append("\n")

    if onchain_plan_limited and onchain_stale:
        content.append(f"  {t('tui.metrics.note_onchain_limited')}", style="dim yellow")
        content.append("\n")
    reasons = set(deriv_reason_codes)
    if onchain_plan_limited:
        reasons.add("plan_limited")
    if onchain_not_implemented:
        reasons.add("not_implemented")
    if reasons:
        content.append(f"  {t('tui.metrics.reason_codes', codes=', '.join(sorted(reasons)))}", style="dim yellow")
        content.append("\n")

    return Panel(content, title=f"[bold]{t('tui.metrics.title')}[/bold]", box=box.ROUNDED, border_style="green", padding=(0, 0))


def build_sparklines(raw_data: dict) -> Panel:
    """Mini sparkline charts for time series data."""
    content = Text()

    # SOPR history
    onchain = raw_data.get("onchain", {})
    sopr_hist = onchain.get("sopr_history", [])
    if sopr_hist:
        vals = [d.get("value", 1.0) for d in sopr_hist]
        content.append(f"  {t('tui.sparklines.sopr_30d')}  ", style="bold cyan")
        content.append(spark_line(vals, 30), style="cyan")
        latest = vals[-1] if vals else 0
        content.append(f"  {latest:.3f}\n", style="bold")

    # Netflow history
    nf_hist = onchain.get("netflow_history", [])
    if nf_hist:
        vals = [d.get("value", 0) for d in nf_hist]
        content.append(f"  {t('tui.sparklines.flow_30d')}  ", style="bold cyan")
        content.append(spark_line(vals, 30), style="cyan")
        latest = vals[-1] if vals else 0
        content.append(f"  {latest:+.0f}\n", style="bold")

    # Funding history
    derivs = raw_data.get("derivatives", {})
    fund_hist = derivs.get("funding_oi_history", [])
    if fund_hist:
        vals = [d.get("funding", 0) for d in fund_hist[-72:]]  # last 3 days
        content.append(f"  {t('tui.sparklines.fund_3d')}  ", style="bold magenta")
        content.append(spark_line(vals, 30), style="magenta")
        latest = vals[-1] if vals else 0
        content.append(f"  {latest:.4f}\n", style="bold")

    # OI history
    if fund_hist:
        vals = [d.get("oi", 0) for d in fund_hist[-72:]]
        content.append(f"  {t('tui.sparklines.oi_3d')}  ", style="bold magenta")
        content.append(spark_line(vals, 30), style="magenta")
        latest = vals[-1] if vals else 0
        content.append(f"  {latest:.1f}B\n", style="bold")

    # Fear & Greed history
    macro = raw_data.get("macro", {})
    fg_hist = macro.get("fear_greed_history", [])
    if fg_hist:
        vals = [d.get("value", 50) for d in fg_hist]
        content.append(f"  {t('tui.sparklines.fg_30d')}  ", style="bold yellow")
        content.append(spark_line(vals, 30), style="yellow")
        latest = vals[-1] if vals else 0
        content.append(f"  {latest}\n", style="bold")

    if not content.plain.strip():
        content.append(f"  {t('tui.sparklines.no_data')}\n", style="dim")

    return Panel(content, title=f"[bold]{t('tui.sparklines.title')}[/bold]", box=box.ROUNDED, border_style="yellow", padding=(0, 0))


def build_agent_summary(result: FusionResult) -> Panel:
    """One-line agent-readable summary."""
    content = Text()
    content.append("  ", style="dim")
    content.append(result.agent_summary, style=f"bold {signal_color(result.fusion_signal)}")
    return Panel(content, title=f"[bold]{t('tui.agent.title')}[/bold]", subtitle="GET /api/signals/fusion", box=box.ROUNDED, border_style="dim", padding=(0, 0))


def build_status_bar(result: FusionResult, refresh_count: int, interval: int) -> Text:
    """Bottom status bar."""
    text = Text()
    text.append(f" ₿ {t('tui.status.title')}", style="bold cyan")
    text.append("  │  ", style="dim")
    text.append(t("tui.status.refresh", count=refresh_count), style="dim")
    text.append("  │  ", style="dim")
    text.append(t("tui.status.every", interval=interval), style="dim")
    text.append("  │  ", style="dim")
    text.append(t("menu.hint"), style="dim cyan")
    text.append("  │  ", style="dim")
    text.append(t("tui.status.exit"), style="dim yellow")
    text.append("  │  ", style="dim")
    ts = result.timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")
    text.append(ts, style="dim cyan")
    return text


def build_full_display(result: FusionResult, raw_data: dict, refresh_count: int, interval: int) -> Layout:
    """Compose the full TUI layout."""
    layout = Layout()

    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
        Layout(name="agent", size=3),
        Layout(name="status", size=1),
    )

    layout["header"].update(build_header(result))

    # Body: left (gauge + sparklines) | right (indicators + metrics)
    layout["body"].split_row(
        Layout(name="left", ratio=2),
        Layout(name="right", ratio=3),
    )

    # Left column
    layout["left"].split_column(
        Layout(name="gauge", size=9),
        Layout(name="sparks"),
    )
    layout["gauge"].update(build_fusion_gauge(result))
    layout["sparks"].update(build_sparklines(raw_data))

    # Right column
    layout["right"].split_column(
        Layout(name="indicators"),
        Layout(name="metrics", size=10),
    )
    layout["indicators"].update(build_indicators_table(result, raw_data))
    layout["metrics"].update(build_key_metrics(result, raw_data))

    layout["agent"].update(build_agent_summary(result))
    layout["status"].update(build_status_bar(result, refresh_count, interval))

    return layout


def build_menu_full_display(result: FusionResult, menu: MenuState, refresh_count: int, interval: int) -> Layout:
    """Full-screen layout with settings menu overlay replacing the body."""
    layout = Layout()

    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="menu"),
        Layout(name="status", size=1),
    )

    layout["header"].update(build_header(result))
    layout["menu"].update(Align.center(build_menu_panel(menu), vertical="middle"))
    layout["status"].update(build_status_bar(result, refresh_count, interval))

    return layout


# ═══════════════════════════════════════════════════
#  COMPACT MODE (for narrow terminals < 100 cols)
# ═══════════════════════════════════════════════════

def build_compact_display(result: FusionResult, raw_data: dict, refresh_count: int, interval: int) -> Text:
    """Compact single-column display for narrow terminals."""
    out = Text()

    # Header
    sig = result.fusion_signal
    out.append("═" * 50 + "\n", style="cyan")
    out.append(f" ₿ {t('tui.compact.signal_fusion')}", style="bold cyan")
    out.append(f"  ${result.btc_price:,.0f}" if result.btc_price else f"  {t('tui.na')}", style="bold")
    out.append(f"  {result.timestamp.strftime('%H:%M:%S')}\n", style="dim")
    out.append("═" * 50 + "\n", style="cyan")

    # Fusion
    all_simulated = not result.data_sources or result.data_sources == ["simulated"]
    out.append(f" {t('tui.compact.fusion')}: ", style="bold")
    out.append(f"{result.fusion_score:.0f}/100 ", style=f"bold {signal_color(sig)}")
    compact_fusion_icon = "─" if all_simulated else signal_icon(sig)
    out.append(f"{compact_fusion_icon} {t(f'signal.{sig.value}').upper()}", style=f"bold {signal_color(sig)}")
    out.append(f"  [{t(f'confidence.{result.confidence.value}')}]\n", style=confidence_style(result.confidence))

    # Layer bars
    compact_layer_labels = {
        "onchain": t("tui.compact.l1"),
        "derivatives": t("tui.compact.l2"),
        "macro": t("tui.compact.l3"),
    }
    for layer in result.layers:
        lbl = compact_layer_labels.get(layer.layer, "??")
        out.append(f" {lbl}: ", style="bold")
        bar_len = 20
        filled = int(layer.score / 100 * bar_len)
        out.append("█" * filled, style=signal_color(layer.signal))
        out.append("░" * (bar_len - filled), style="dim")
        compact_layer_icon = "─" if layer.source == "simulated" else signal_icon(layer.signal)
        out.append(f" {layer.score:.0f} {compact_layer_icon}\n", style=signal_color(layer.signal))

    out.append("─" * 50 + "\n", style="dim")

    # Indicators
    onchain = raw_data.get("onchain", {})
    onchain_plan_limited = bool(onchain.get("plan_limited", False)) and ("onchain" in (result.stale_sources or []))
    limited_onchain_keys = {"sth_sopr", "exchange_netflow", "accumulation_score"}
    for layer in result.layers:
        for ind in layer.indicators:
            sc = signal_color(ind.signal)
            out.append(f" {_pad_left(ind.name, 22)}: ", style="dim")
            if layer.layer == "onchain" and onchain_plan_limited and ind.key in limited_onchain_keys:
                out.append(f"{_pad_left(t('tui.status_text.plan_limited'), 10)}", style="yellow")
                out.append("  ─\n", style="yellow")
            else:
                out.append(f"{format_value(ind.value):>10}", style=sc)
                compact_ind_icon = "─" if layer.source == "simulated" else signal_icon(ind.signal)
                out.append(f"  {compact_ind_icon}\n", style=sc)

    if onchain_plan_limited:
        out.append(f" {t('tui.status_text.onchain_limited_compact')}\n", style="dim yellow")

    out.append("─" * 50 + "\n", style="dim")

    # Sparklines
    onchain = raw_data.get("onchain", {})
    sopr_hist = onchain.get("sopr_history", [])
    if sopr_hist:
        vals = [d.get("value", 1.0) for d in sopr_hist]
        out.append(f" {t('tui.compact.sopr')} ", style="cyan")
        out.append(spark_line(vals, 25), style="cyan")
        out.append(f" {vals[-1]:.3f}\n")

    derivs = raw_data.get("derivatives", {})
    fund_hist = derivs.get("funding_oi_history", [])
    if fund_hist:
        vals = [d.get("funding", 0) for d in fund_hist[-48:]]
        out.append(f" {t('tui.compact.fund')} ", style="magenta")
        out.append(spark_line(vals, 25), style="magenta")
        out.append(f" {vals[-1]:.4f}\n")

    out.append("─" * 50 + "\n", style="dim")
    out.append(f" {t('tui.compact.status', count=refresh_count, interval=interval)} │ {t('menu.hint')}\n", style="dim")

    return out


def build_compact_menu_display(menu: MenuState) -> Text:
    """Compact menu display for narrow terminals."""
    titles = {
        MenuPage.MAIN: t("menu.title"),
        MenuPage.WEIGHTS: t("menu.weights.title"),
        MenuPage.THRESHOLDS: t("menu.thresholds.title"),
        MenuPage.REFRESH: t("menu.refresh.title"),
    }
    title = titles.get(menu.page, t("menu.title"))

    out = Text()
    out.append("═" * 50 + "\n", style="cyan")
    out.append(f" \u2699 {title}\n", style="bold cyan")
    out.append("═" * 50 + "\n", style="cyan")
    out.append("\n")

    if menu.page == MenuPage.MAIN:
        cur_lang = get_language()
        lang_display = t(f"menu.language.{cur_lang}")
        out.append(f"  [1] {_pad_right(t('menu.language'), 12)} {lang_display}\n", style="bold")
        w = f"{settings.weight_onchain:.2f}/{settings.weight_derivatives:.2f}/{settings.weight_macro:.2f}"
        out.append(f"  [2] {_pad_right(t('menu.weights'), 12)} {w}\n", style="bold")
        th = f"\u2265{settings.bullish_threshold:.0f} \u2264{settings.bearish_threshold:.0f}"
        out.append(f"  [3] {_pad_right(t('menu.thresholds'), 12)} {th}\n", style="bold")
        out.append(f"  [4] {_pad_right(t('menu.refresh'), 12)} {menu.interval}s\n", style="bold")
        footer = t("menu.close")

    elif menu.page == MenuPage.WEIGHTS:
        weights = [
            (f"L1 {t('menu.weights.onchain')}", settings.weight_onchain),
            (f"L2 {t('menu.weights.derivatives')}", settings.weight_derivatives),
            (f"L3 {t('menu.weights.macro')}", settings.weight_macro),
        ]
        for i, (label, val) in enumerate(weights, 1):
            sel = "\u25b6" if menu.selected == i else " "
            out.append(f" {sel}[{i}] {_pad_right(label, 16)} {_weight_bar(val, 5)} {val:.2f}\n",
                        style="bold" if menu.selected == i else "")
        out.append(f"\n  {t('menu.weights.hint')}\n", style="dim")
        footer = t("menu.back")

    elif menu.page == MenuPage.THRESHOLDS:
        items = [
            (t("menu.thresholds.bullish"), f"\u2265 {settings.bullish_threshold:.1f}"),
            (t("menu.thresholds.bearish"), f"\u2264 {settings.bearish_threshold:.1f}"),
        ]
        for i, (label, val) in enumerate(items, 1):
            sel = "\u25b6" if menu.selected == i else " "
            out.append(f" {sel}[{i}] {_pad_right(label, 10)} {val}\n",
                        style="bold" if menu.selected == i else "")
        out.append(f"\n  {t('menu.thresholds.hint')}\n", style="dim")
        footer = t("menu.back")

    elif menu.page == MenuPage.REFRESH:
        out.append(f"  {menu.interval}s\n", style="bold green")
        out.append(f"\n  {t('menu.refresh.hint')}\n", style="dim")
        footer = t("menu.back")

    else:
        footer = t("menu.close")

    flash = menu.get_flash()
    if flash:
        out.append(f"\n  \u2713 {flash}\n", style="bold green")

    out.append(f"\n  {footer}\n", style="dim")
    return out


# ═══════════════════════════════════════════════════
#  MAIN LOOP
# ═══════════════════════════════════════════════════

async def run_tui(interval: int = 60, compact: bool = False):
    """Main TUI event loop."""
    engine = SignalEngine()
    refresh_count = 0
    menu = MenuState(interval=interval)
    key_reader = KeyReader()

    console.print(f"\n[bold cyan]₿ {t('tui.starting')}[/bold cyan]\n")

    # Determine layout mode
    term_width = console.width
    use_compact = compact or term_width < 100

    if use_compact:
        console.print(f"[dim]{t('tui.compact_mode')}[/dim]\n")

    loop = asyncio.get_event_loop()
    key_reader.start(loop)

    def _render(result, raw_data):
        """Build display for current state."""
        iv = menu.interval
        if menu.active:
            if use_compact:
                return build_compact_menu_display(menu)
            return build_menu_full_display(result, menu, refresh_count, iv)
        elif use_compact:
            return build_compact_display(result, raw_data, refresh_count, iv)
        return build_full_display(result, raw_data, refresh_count, iv)

    try:
        with Live(console=console, refresh_per_second=1, screen=not use_compact) as live:
            while True:
                try:
                    result = await engine.refresh()
                    raw_data = engine.get_raw_data()
                    refresh_count += 1
                    live.update(_render(result, raw_data))

                except Exception as e:
                    console.print(f"[red]{t('tui.error', error=e)}[/red]")

                # Wait for next refresh, responding to keypresses immediately
                deadline = time.monotonic() + menu.interval
                while time.monotonic() < deadline:
                    remaining = deadline - time.monotonic()
                    key = await key_reader.get_key(timeout=min(remaining, 0.3))
                    if key and handle_menu_key(key, menu):
                        try:
                            live.update(_render(result, raw_data))
                        except Exception:
                            pass
                        # If interval changed, recalculate deadline
                        new_deadline = time.monotonic() + menu.interval
                        if new_deadline < deadline:
                            deadline = new_deadline
                    elif key is None and remaining <= 0:
                        break

    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        key_reader.stop(loop)
        await engine.close()
        console.print(f"\n[dim]{t('tui.shutdown')}[/dim]")


def main():
    i18n_init(settings.language)

    parser = argparse.ArgumentParser(
        description=t("tui.cli.description"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python tui.py                     # Default: 60s refresh, auto layout
  python tui.py -i 30               # Refresh every 30 seconds
  python tui.py --compact           # Force compact single-column mode
  python tui.py -i 120 --compact    # Slow refresh, compact mode
        """,
    )
    parser.add_argument(
        "-i", "--interval",
        type=int,
        default=60,
        help=t("tui.cli.interval_help"),
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help=t("tui.cli.compact_help"),
    )
    args = parser.parse_args()

    asyncio.run(run_tui(interval=args.interval, compact=args.compact))


if __name__ == "__main__":
    main()
