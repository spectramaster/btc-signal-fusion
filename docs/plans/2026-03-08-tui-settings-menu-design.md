# TUI Settings Menu Design

## Problem
Users need to switch language (en/zh) at runtime without restarting the TUI. The menu should be extensible for future settings.

## Approach
Keyboard-driven overlay menu using standard library (`termios`/`select`) for non-blocking input. No new dependencies.

## Keyboard Input
- Register stdin as an asyncio reader in the event loop
- `tty.setraw()` for single-keypress detection, restore on exit
- Keys: `m` opens menu, `ESC` closes, digit keys select items

## Menu State Machine
Two states: `Normal` (dashboard) and `Menu` (overlay). Data refreshes continue in both states.

## Menu Structure
```
menu_items = [
    {"key": "1", "label_key": "menu.language", "action": toggle_language},
    # Future: refresh interval, layout mode, etc.
]
```

## Language Toggle Flow
1. User presses `m` → menu opens
2. User presses `1` → language cycles en→zh→en
3. `i18n.init(new_lang)` reloads translations
4. `.env` file updated with `LANGUAGE=xx`
5. Menu re-renders in new language immediately

## .env Persistence
`save_setting(key, value)` in `config.py` — reads `.env`, replaces or appends the setting, writes back.

## Files Changed
- `tui.py` — keyboard listener, menu rendering, status bar hint
- `config.py` — `save_setting()` function
- `locales/en.json` — menu translation keys
- `locales/zh.json` — menu translation keys
