"""Convertisseur Markdown minimal, sans dépendance, pour les pages éditoriales et
les tutoriels.

Pris en charge : titres # à ###, séparateur ---, listes « - » ou « * »,
paragraphes, retour forcé (deux espaces en fin de ligne), **gras**, *italique*,
`code`, [liens](url) et blocs de code ```. Le texte est échappé avant tout
balisage : une page ne peut pas injecter de HTML. Les liens http(s) s'ouvrent dans
un nouvel onglet.
"""

from __future__ import annotations

import html
import re

# Motifs inline, appliqués à du texte déjà échappé (cf. _inline pour le code).
_CODE = re.compile(r"`([^`]+)`")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
# Marqueur d'un span code mis de côté ; \x00 ne peut pas figurer dans le texte.
_CODE_MARK = re.compile("\x00(\\d+)\x00")


def _link_sub(m: re.Match) -> str:
    text, url = m.group(1), m.group(2)
    ext = ' target="_blank" rel="noopener"' if url.startswith(("http://", "https://")) else ""
    return f'<a href="{url}"{ext}>{text}</a>'


def _inline(text: str) -> str:
    """Balisage inline d'un texte déjà échappé. Les spans `code` sont mis de côté
    puis restaurés, pour que leur contenu ne soit pas réinterprété."""
    codes: list[str] = []

    def _stash(m: re.Match) -> str:
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    text = _CODE.sub(_stash, text)
    text = _LINK.sub(_link_sub, text)
    text = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", text)
    text = _ITALIC.sub(lambda m: f"<em>{m.group(1)}</em>", text)
    return _CODE_MARK.sub(lambda m: f"<code>{codes[int(m.group(1))]}</code>", text)


# Ligne de commentaire d'un bloc de code : « # » ou « -- » en début de ligne
# (Python, shell, SQL). Pas d'analyse par langage, ce qui suffit pour les tutos.
_CODE_COMMENT = re.compile(r"^\s*(#|--)")


# Retour forcé : deux espaces en fin de ligne. Le <br> est posé après échappement,
# donc un « <br> » écrit dans la source reste du texte.
_BR = "<br>"
_HARD_BREAK = "  "


def _highlight_code(lines: list[str]) -> str:
    """Assemble les lignes d'un bloc de code en colorant les commentaires
    (classe tok-comment)."""
    return "\n".join(f'<span class="tok-comment">{ln}</span>'
                     if _CODE_COMMENT.match(ln) else ln
                     for ln in lines)


def _emit_code(lines: list[str]) -> str:
    """Bloc <pre><code>, commun au bloc fermé et à celui resté ouvert en fin de texte."""
    return "<pre><code>" + _highlight_code(lines) + "</code></pre>"


def to_html(md: str) -> str:
    """Convertit du Markdown (sous-ensemble ci-dessus) en HTML."""
    lines = html.escape(md, quote=False).splitlines()
    out: list[str] = []
    para: list[str] = []
    list_items: list[str] = []
    in_code = False
    code_lines: list[str] = []

    def flush_para():
        if para:
            # Lignes jointes par une espace, sauf après un <br> ; le <br> final est retiré.
            text = "".join(ln if ln.endswith(_BR) else ln + " " for ln in para)
            out.append(f"<p>{_inline(text.rstrip().removesuffix(_BR))}</p>")
            para.clear()

    def flush_list():
        if list_items:
            lis = "".join(f"<li>{_inline(it)}</li>" for it in list_items)
            out.append(f"<ul>{lis}</ul>")
            list_items.clear()

    for raw in lines:
        # Dans un bloc de code : lignes gardées telles quelles jusqu'au ``` suivant.
        if in_code:
            if raw.strip().startswith("```"):
                out.append(_emit_code(code_lines))
                code_lines.clear()
                in_code = False
            else:
                code_lines.append(raw)
            continue

        line = raw.rstrip()
        stripped = line.strip()

        if not stripped:                          # ligne vide : ferme les blocs
            flush_para()
            flush_list()
            continue

        if stripped.startswith("```"):            # ouverture d'un bloc de code
            flush_para()
            flush_list()
            in_code = True
            continue

        if re.fullmatch(r"-{3,}", stripped):      # séparateur
            flush_para()
            flush_list()
            out.append("<hr>")
            continue

        h = re.match(r"(#{1,3})\s+(.*)", stripped)  # titre
        if h:
            flush_para()
            flush_list()
            level = len(h.group(1))
            out.append(f"<h{level}>{_inline(h.group(2).strip())}</h{level}>")
            continue

        item = re.match(r"[-*]\s+(.*)", stripped)   # item de liste
        if item:
            flush_para()
            list_items.append(item.group(1).strip())
            continue

        # Ligne de paragraphe : une liste en cours est close.
        flush_list()
        # `line` a perdu les espaces de fin : le retour forcé se lit sur `raw`.
        para.append(stripped + (_BR if raw.endswith(_HARD_BREAK) else ""))

    if in_code:      # bloc de code jamais refermé
        out.append(_emit_code(code_lines))
    flush_para()
    flush_list()
    return "\n".join(out)


_SECTION_H2 = re.compile(r"^##\s+(.+)$")


def split_sections(md: str) -> tuple[str, list[tuple[str, str]]]:
    """Découpe un Markdown en sections « ## » pour les onglets. Renvoie (intro_html,
    [(titre, corps_html)]), l'intro étant ce qui précède le premier « ## ». Un « ## »
    dans un bloc de code n'est pas un séparateur."""
    intro: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    in_code = False
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("```"):
            in_code = not in_code
            (sections[-1][1] if sections else intro).append(line)
            continue
        m = None if in_code else _SECTION_H2.match(s)
        if m:
            sections.append((m.group(1).strip(), []))
        elif sections:
            sections[-1][1].append(line)
        else:
            intro.append(line)
    return (to_html("\n".join(intro)).strip(),
            [(title, to_html("\n".join(body))) for title, body in sections])
