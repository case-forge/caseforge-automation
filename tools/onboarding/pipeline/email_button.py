
from __future__ import annotations

import html

DEFAULT_LABEL = "Click here to sign"


COLOURS = {"blue": "#1a56a0", "green": "#047857", "red": "#8b2e2e"}


def _cell(url: str, label: str, colour: str = "blue") -> str:
    if not str(url or "").startswith("https://"):
        raise ValueError("The signing link must be an https URL.")
    if colour not in COLOURS:
        raise ValueError("Unknown button colour.")
    link = html.escape(str(url), quote=True)
    fill = COLOURS[colour]
    return (
        f'<td bgcolor="{fill}" style="background-color:{fill};padding:6px 16px;">'
        f'<a href="{link}" style="font-family:Arial,sans-serif;font-size:14px;font-weight:bold;color:#ffffff;text-decoration:none;">'
        f"{html.escape(label)}</a></td>"
    )


_TABLE = '<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="border-collapse:collapse"><tr>'


def button(url: str, label: str = DEFAULT_LABEL, colour: str = "blue") -> str:
    return f"{_TABLE}{_cell(url, label, colour)}</tr></table>"


def outline_button(url: str, label: str) -> str:
    if not str(url or "").startswith("https://"):
        raise ValueError("The link must be an https URL.")
    link = html.escape(str(url), quote=True)
    return (
        f'{_TABLE}<td bgcolor="#ffffff" style="background-color:#ffffff;border:1px solid #1a56a0;padding:6px 16px;">'
        f'<a href="{link}" style="font-family:Arial,sans-serif;font-size:14px;font-weight:bold;color:#1a56a0;text-decoration:none;">'
        f"{html.escape(label)}</a></td></tr></table>"
    )


PROGRESS_STEPS = (
    "Sign your documents",
    "Sign Legal Aid forms",
    "Application sent to court",
    "Order received",
    "You attend court",
    "Order made final",
)


def progress(current: int, src: str) -> str:
    if not str(src or "").startswith("https://"):
        raise ValueError("The picture must be linked from an https address.")
    if not 1 <= current <= len(PROGRESS_STEPS):
        raise ValueError("The progress step must be 1 to 6.")
    cells = []
    for number, label in enumerate(PROGRESS_STEPS, start=1):
        here = number == current
        cells.append(
            f'<td width="17%" align="center" valign="top" style="font-family:Arial,sans-serif;font-size:10px;'
            f'color:{"#000000" if here else "#7a7a7a"};font-weight:{"bold" if here else "normal"};padding:0 4px;">'
            f"Step {number}<br>{html.escape(label)}</td>"
        )
    alt = html.escape(f"Step {current} of 6: {PROGRESS_STEPS[current - 1].lower()}", quote=True)
    return (
        '<table role="presentation" width="440" cellspacing="0" cellpadding="0" border="0" '
        'style="border-collapse:collapse;width:440px;max-width:100%;">'
        f'<tr><td colspan="6"><img src="{html.escape(str(src), quote=True)}" width="440" height="47" alt="{alt}" '
        'style="display:block;width:100%;max-width:440px;height:auto;border:0;"></td></tr>'
        f'<tr>{"".join(cells)}</tr></table>'
    )


def button_row(buttons: list[tuple[str, str]]) -> str:
    if not buttons:
        raise ValueError("A button row needs at least one button.")
    return _TABLE + '<td width="12" style="width:12px;">&nbsp;</td>'.join(_cell(u, l) for u, l in buttons) + "</tr></table>"


def statement_block(ws_url: str, ws_label: str, loa_url: str = "", loa_label: str = "", paragraphs: list[str] | None = None) -> str:
    row = button_row([(ws_url, ws_label)] + ([(loa_url, loa_label)] if loa_url else []))
    lines = [str(p).strip() for p in paragraphs or [] if str(p).strip()]
    if not lines:
        return row
    text = "".join(f'<div style="font-family:Arial,sans-serif;font-size:12pt;margin:0 0 10px 0;">{html.escape(line)}</div>' for line in lines)
    return f'{row}<div><br></div><div style="border-left:3px solid #1a56a0;padding-left:12px;">{text}</div><div><br></div>{row}'


TIMELINE_STEPS = (
    "Sign your Letter of Authority and Witness Statement",
    "Complete your Legal Aid application",
    "Your application goes to court",
    "You receive the order",
)


def timeline(current: int = 1) -> str:
    if not 1 <= current <= len(TIMELINE_STEPS):
        raise ValueError("The timeline step must be 1 to 4.")
    dots, labels = [], []
    for number, label in enumerate(TIMELINE_STEPS, start=1):
        done = number <= current
        dot = "&#9679;" if done else "&#9675;"
        colour = "#000000" if done else "#7a7a7a"
        weight = "bold" if number == current else "normal"
        if number > 1:
            rule = "#000000" if number <= current else "#b5b5b5"
            dots.append(
                '<td width="40" valign="middle"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
                f'style="border-collapse:collapse"><tr><td height="2" bgcolor="{rule}" style="background-color:{rule};font-size:1px;line-height:2px;">&nbsp;</td></tr></table></td>'
            )
            labels.append('<td width="40">&nbsp;</td>')
        dots.append(f'<td align="center" style="font-family:Arial,sans-serif;font-size:22px;line-height:22px;color:{colour};">{dot}</td>')
        labels.append(
            f'<td align="center" valign="top" style="font-family:Arial,sans-serif;font-size:11px;color:{colour};font-weight:{weight};">'
            f"Step {number}<br>{html.escape(label)}</td>"
        )
    return (
        '<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="border-collapse:collapse">'
        f'<tr>{"".join(dots)}</tr><tr>{"".join(labels)}</tr></table>'
    )
