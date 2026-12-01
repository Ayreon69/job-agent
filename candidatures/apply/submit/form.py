"""An unknown application form, as the generic submitter sees it (session 31).

The page is read in the browser, not parsed from saved HTML: application
forms are built by scripts, and the hidden native <select> behind a widget
(Chosen, Select2) is the field that counts. Every field found is tagged on
the page with `data-ja-key` (a radio group: `data-ja-key` + `data-ja-opt`
per option), so filling it later needs no fragile selector.

What is read for each field: its kind, its label as the candidate sees it
(label, fieldset legend, aria-*, or the nearby text), required or not (the
attribute, aria-required, or the « * » / « requis » most forms print
instead), the options of a list or a radio group, the accepted files.
Cookie banners are left out: their switches are not part of the form.

Buttons are tagged with `data-ja-btn` and classified by their text: the
button that moves to the next step, the one that sends the application.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

TEXT_KINDS = {"text", "email", "tel", "url", "number", "date", "textarea"}
CHOICE_KINDS = {"select", "radio"}

# Anchored at the start of the button text: « Postuler via LinkedIn » is
# excluded separately, « Envoyer ma candidature » is final.
NEXT_RE = re.compile(r"^(suivant|continuer|étape suivante|valider et continuer|enregistrer et continuer|next|"
                     r"continue|save and continue|weiter)\b", re.IGNORECASE)
FINAL_RE = re.compile(r"^(envoyer|soumettre|postuler|terminer|valider (ma |la )?candidature|confirmer (ma |la )?"
                      r"candidature|submit|send|apply|finish|absenden|bewerbung (absenden|senden)|jetzt bewerben)\b",
                      re.IGNORECASE)
APPLY_RE = re.compile(r"^(postuler|candidater|postulez|je postule|postuler maintenant|déposer (ma|une) candidature|"
                      r"répondre à (cette|l')offre|apply|apply now|jetzt bewerben|bewerben)\b", re.IGNORECASE)
THIRD_PARTY_RE = re.compile(r"linkedin|google|facebook|apple|xing|indeed", re.IGNORECASE)
COOKIES_RE = re.compile(r"(uniquement|seulement|only).{0,30}(n[ée]cessaires|essentiels|essential|necessary)|"
                        r"tout refuser|refuser|continuer sans accepter|reject( all)?|decline|ablehnen|nur notwendige",
                        re.IGNORECASE)
CONFIRMATION_RE = re.compile(
    r"merci (pour|de) votre candidature|votre candidature (a (bien )?été |est )?(envoyée|reçue|transmise|enregistrée)|"
    r"candidature (envoyée|reçue|transmise)|nous avons (bien )?reçu votre candidature|"
    r"thank you for (your )?appl|application (has been |was )?(received|submitted|sent)|"
    r"vielen dank für ihre bewerbung|bewerbung (wurde )?(erfolgreich )?(versendet|übermittelt|eingegangen)",
    re.IGNORECASE)


@dataclass
class FormField:
    key: str                     # data-ja-key on the page
    kind: str                    # text, email, tel, url, number, date, textarea, select, radio, checkbox, file
    label: str
    required: bool
    options: list[str] = field(default_factory=list)
    name: str = ""
    maxlength: int | None = None
    multiple: bool = False
    listbox: str = ""            # id of the suggestion list of an autocomplete field (address…)

    def describe(self) -> dict:
        """What the model sees: no value, no name attribute."""
        d = {"key": self.key, "type": self.kind, "libelle": self.label, "obligatoire": self.required}
        if self.options:
            d["options"] = self.options[:40] + (["…"] if len(self.options) > 40 else [])
        return d


@dataclass
class Button:
    key: str                     # data-ja-btn on the page
    text: str
    submit: bool                 # type=submit
    in_form: bool                # inside the <form> that holds the fields


def fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().strip()


READ_JS = r"""
(prefix) => {
  const txt = e => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const banner = /cookie|consent-banner|cky-|ckySwitch|onetrust|didomi|usercentrics|cmp-|axeptio|tarteaucitron/i;
  const inBanner = el => {
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      const s = (p.id || '') + ' ' + (typeof p.className === 'string' ? p.className : '');
      if (banner.test(s)) return true;
    }
    return false;
  };
  const visible = el => !!(el && (el.offsetParent || el.getClientRects().length));
  const byIds = ids => ids ? ids.split(/\s+/).map(i => txt(document.getElementById(i))).join(' ').trim() : '';
  const labelFor = id => {
    if (!id) return '';
    const l = document.querySelector(`label[for="${CSS.escape(id)}"]`);
    return l ? txt(l) : '';
  };
  const bareLabel = el => labelFor(el.id) || (el.closest('label') ? txt(el.closest('label')) : '')
    || el.getAttribute('aria-label') || byIds(el.getAttribute('aria-labelledby')) || '';
  const ownLabel = el => {
    // A field inside a fieldset: the legend carries the question (« Date de
    // naissance * »), the field's own label is often generic (« date »).
    const own = bareLabel(el);
    const fs = el.type === 'radio' ? null : el.closest('fieldset');
    const legend = fs && fs.querySelector('legend') ? txt(fs.querySelector('legend')) : '';
    if (legend && !own.includes(legend) && !legend.includes(own)) return own ? `${legend} — ${own}` : legend;
    return own || legend;
  };
  const nearby = el => {
    let p = el.parentElement;
    for (let k = 0; k < 4 && p; k++, p = p.parentElement) { const t = txt(p); if (t && t.length < 240) return t; }
    return '';
  };
  const groupLabel = (radios, optionTexts) => {
    for (let p = radios[0].parentElement; p && p !== document.body; p = p.parentElement) {
      if (p.tagName === 'FIELDSET') { const lg = p.querySelector('legend'); if (lg && txt(lg)) return txt(lg); }
      const role = p.getAttribute('role');
      if (role === 'radiogroup' || role === 'group') {
        const t = p.getAttribute('aria-label') || byIds(p.getAttribute('aria-labelledby'));
        if (t) return t;
      }
      if (p.id) { const t = labelFor(p.id); if (t) return t; }
      if (radios.every(r => p.contains(r))) {
        let t = txt(p);
        for (const o of optionTexts) t = t.split(o).join(' ');
        t = t.replace(/\s+/g, ' ').trim();
        if (t) return t.slice(0, 240);
      }
    }
    return '';
  };
  document.querySelectorAll('[data-ja-key]').forEach(e => { e.removeAttribute('data-ja-key'); e.removeAttribute('data-ja-opt'); });
  const out = [];
  const groups = new Map();
  let n = 0;
  // A star drawn by CSS (Workable, 6703: « * » in the ::after of the box's
  // styled wrapper), out of the text: read on the box's own wrapper and label.
  const cssStar = (el) => [el.parentElement, el.closest('label')].some(p => p &&
    ['::before', '::after'].some(ps => /^["']\s*\*\s*["']$/.test(getComputedStyle(p, ps).content || '')));
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'password', 'search'].includes(type)) continue;
    if (el.disabled || inBanner(el)) continue;
    if (type !== 'select' && el.readOnly) continue;          // widget internals (« Search options »)
    const vis = visible(el);
    const label = el.closest('label');
    const widget = type === 'select' && !vis && el.nextElementSibling && visible(el.nextElementSibling);
    const styled = (type === 'radio' || type === 'checkbox') && label && visible(label);
    if (!vis && !(type === 'file' || widget || styled)) continue;
    if (type === 'radio') {
      const g = el.name || ('_r' + n);
      if (!groups.has(g)) {
        const f = {key: prefix + (n++), kind: 'radio', raw: '', required: false, options: [], name: el.name || '', radios: []};
        groups.set(g, f); out.push(f);
      }
      const f = groups.get(g);
      el.setAttribute('data-ja-key', f.key);
      el.setAttribute('data-ja-opt', String(f.options.length));
      f.options.push(ownLabel(el) || el.value);
      f.radios.push(el);
      if (el.required || el.getAttribute('aria-required') === 'true') f.required = true;
      // Already chosen on arrival: a draft the site restored (Workable, 6703,
      // drops `required` once a group is answered). Answered again and shown,
      // never kept unseen.
      if (el.checked) f.required = true;
      continue;
    }
    const key = prefix + (n++);
    el.setAttribute('data-ja-key', key);
    out.push({
      key, kind: type, raw: ownLabel(el) || el.placeholder || nearby(el),
      required: el.required || el.getAttribute('aria-required') === 'true' || (type === 'checkbox' && cssStar(el)),
      options: type === 'select' ? [...el.options].filter(o => o.value !== '' && !o.disabled).map(o => txt(o)) : [],
      name: el.name || el.id || '', maxlength: el.maxLength > 0 ? el.maxLength : null, multiple: !!el.multiple,
      listbox: type === 'text' && el.getAttribute('role') === 'combobox'
               && el.getAttribute('aria-autocomplete') === 'list' ? (el.getAttribute('aria-controls') || '') : '',
    });
  }
  for (const f of out) {
    if (f.kind === 'radio') { f.raw = groupLabel(f.radios, f.options) || nearby(f.radios[0]); delete f.radios; }
  }
  const password = [...document.querySelectorAll('input[type=password]')].some(e => visible(e) && !inBanner(e));
  return {fields: out, password};
}
"""

BUTTONS_JS = r"""
() => {
  const visible = el => !!(el && (el.offsetParent || el.getClientRects().length));
  const banner = /cookie|consent-banner|cky-|onetrust|didomi|usercentrics|cmp-|axeptio|tarteaucitron/i;
  const inBanner = el => {
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      const s = (p.id || '') + ' ' + (typeof p.className === 'string' ? p.className : '');
      if (banner.test(s)) return true;
    }
    return false;
  };
  const first = document.querySelector('[data-ja-key]');
  const form = first ? first.closest('form') : null;
  document.querySelectorAll('[data-ja-btn]').forEach(e => e.removeAttribute('data-ja-btn'));
  let n = 0;
  return [...document.querySelectorAll('button, input[type=submit], input[type=button], a[role=button], [role=button]')]
    .filter(b => visible(b) && !b.disabled && b.getAttribute('aria-disabled') !== 'true' && !inBanner(b))
    .map(b => {
      const key = 'b' + (n++);
      b.setAttribute('data-ja-btn', key);
      return {key, text: (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 80),
              submit: (b.type || '').toLowerCase() === 'submit', in_form: !!(form && form.contains(b))};
    })
    .filter(b => b.text);
}
"""

ERRORS_JS = r"""
() => {
  const visible = el => !!(el && (el.offsetParent || el.getClientRects().length));
  const texts = new Set();
  for (const el of document.querySelectorAll('[role=alert], [aria-invalid=true], .error, .errors, .invalid-feedback, '
       + '.field-error, .form-error, .has-error .help-block, [class*="error-message"], [class*="errorMessage"]')) {
    if (!visible(el)) continue;
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t && t.length < 200) texts.add(t);
  }
  return [...texts].slice(0, 8);
}
"""

STAR_RE = re.compile(r"\*|\b(requis|required|obligatoire|pflichtfeld)\b", re.IGNORECASE)


def clean_label(raw: str) -> str:
    text = re.sub(r"\s*\*\s*", " ", raw or "")
    text = re.sub(r"^\s*(requis|required|obligatoire)\s*[.:]?\s*|\s*(requis|required|obligatoire)\s*$", "", text,
                  flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()[:300]


def read_fields(page, prefix: str = "f") -> tuple[list[FormField], bool]:
    """The fields of the page (tagged with data-ja-key) and whether a
    password field is shown (a sign-in or account page)."""
    data = page.evaluate(READ_JS, prefix)
    fields = [FormField(key=f["key"], kind=f["kind"], label=clean_label(f["raw"]),
                        required=bool(f["required"]) or bool(STAR_RE.search(f["raw"] or "")),
                        options=[o for o in f["options"] if o], name=f.get("name") or "",
                        maxlength=f.get("maxlength"), multiple=bool(f.get("multiple")),
                        listbox=f.get("listbox") or "")
              for f in data["fields"]]
    return fields, bool(data["password"])


def read_buttons(page) -> list[Button]:
    return [Button(**b) for b in page.evaluate(BUTTONS_JS)]


def _pick(buttons: list[Button], pattern: re.Pattern) -> Button | None:
    matches = [b for b in buttons if pattern.search(b.text) and not THIRD_PARTY_RE.search(b.text)]
    in_form = [b for b in matches if b.in_form] or matches
    # The form's own submit button wins; among several, the last one (forms end with it).
    return next((b for b in reversed(in_form) if b.submit), in_form[-1] if in_form else None)


def final_button(buttons: list[Button]) -> Button | None:
    return _pick(buttons, FINAL_RE)


def next_button(buttons: list[Button]) -> Button | None:
    return _pick(buttons, NEXT_RE)


def visible_errors(page) -> list[str]:
    return page.evaluate(ERRORS_JS)


def match_option(options: list[str], wanted: str) -> str | None:
    """The option the candidate meant: same text, accents and case aside,
    else the only option starting with it."""
    w = fold(wanted)
    exact = [o for o in options if fold(o) == w]
    if exact:
        return exact[0]
    starts = [o for o in options if fold(o).startswith(w)]
    return starts[0] if len(starts) == 1 else None


def fill(page, f: FormField, value: str | bool | dict) -> str:
    """Types, picks or ticks one field; returns what the page now holds,
    read back (the trace shows the page's value, not the intent)."""
    loc = page.locator(f'[data-ja-key="{f.key}"]')
    if f.kind == "file":
        loc.first.set_input_files(value)
        return value["name"]
    if f.kind == "checkbox":
        box = loc.first
        if box.is_checked() != bool(value):
            try:
                if value:
                    box.check(force=True)
                else:
                    box.uncheck(force=True)
            except Exception as exc:   # styled box: the input itself ignores the click
                logger.info("case « %s » : clic sans effet (%s), clic sur son libellé", f.label[:50],
                            type(exc).__name__)
                box.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e.parentElement).click()")
            if box.is_checked() != bool(value):
                # Last resort, as the candidate's click would: the state, then
                # the events a framework listens to.
                box.evaluate("(e, v) => { e.checked = v; ['input', 'change'].forEach(t => "
                             "e.dispatchEvent(new Event(t, {bubbles: true}))); }", bool(value))
        return "coché" if box.is_checked() else "non coché"
    if f.kind == "radio":
        i = f.options.index(value)
        opt = page.locator(f'[data-ja-key="{f.key}"][data-ja-opt="{i}"]')
        try:
            opt.check(force=True)
        except Exception as exc:   # styled option (Workable, 6703): something else takes the click
            logger.info("option « %s » de « %s » : clic sans effet (%s), clic sur son libellé", value,
                        f.label[:50], type(exc).__name__)
            opt.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e.parentElement).click()")
        if not opt.is_checked():
            # Last resort, as for a checkbox: the state, then the events.
            opt.evaluate("e => { e.checked = true; ['input', 'change'].forEach(t => "
                         "e.dispatchEvent(new Event(t, {bubbles: true}))); }")
        return value if opt.is_checked() else ""
    if f.kind == "select":
        loc.first.select_option(label=value, force=True)
        # Widgets (Chosen, Select2) listen to change and their own events.
        loc.first.evaluate("""e => { e.dispatchEvent(new Event('change', {bubbles: true}));
            if (window.jQuery) { window.jQuery(e).trigger('chosen:updated').trigger('change.select2'); } }""")
        return loc.first.evaluate("e => e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : ''")
    if f.listbox:
        return pick_suggestion(page, loc.first, f, value)
    loc.first.fill(value)
    return loc.first.input_value()


def same_place(wanted: str, suggestion: str) -> bool:
    """A suggestion is the candidate's address when it holds all its numbers
    (house number, postcode): « 12 rue X, 1200 Ville » ↔ « Rue X 12, 1200
    Ville, Suisse »."""
    numbers = set(re.findall(r"\d+", wanted))
    return bool(numbers) and numbers <= set(re.findall(r"\d+", suggestion))


def pick_suggestion(page, box, f: FormField, value: str) -> str:
    """An autocomplete field (address) keeps only a suggestion picked from
    its list: typed text alone leaves the hidden fields (city, postcode)
    empty and the site refuses the form (session 31, seen on a real site).
    Types as a person would, picks the suggestion matching the address, and
    fails when there is none: never sent with a typed-only value."""
    box.click()
    box.fill("")
    box.press_sequentially(value, delay=40)
    options = page.locator(f'[id="{f.listbox}"] [role=option]')
    try:
        options.first.wait_for(state="visible", timeout=8000)
    except Exception as exc:
        raise ValueError(f"« {f.label} » : aucune suggestion proposée pour l'adresse") from exc
    texts = [t.strip() for t in options.all_inner_texts()]
    i = next((i for i, t in enumerate(texts) if same_place(value, t)), None)
    if i is None:
        raise ValueError(f"« {f.label} » : aucune suggestion ne correspond à l'adresse ({' | '.join(texts[:3])})")
    options.nth(i).click()
    page.wait_for_timeout(1000)
    got = box.input_value()
    logger.info("« %s » : suggestion choisie « %s »", f.label[:40], got)
    return got


def decline_cookies(page) -> str | None:
    """Clicks the banner's refusal (essential cookies only) if one shows."""
    for role in ("button", "link"):
        for el in page.get_by_role(role).all():
            try:
                text = (el.inner_text(timeout=300) or "").strip()
                if el.is_visible() and COOKIES_RE.search(text) and len(text) < 60:
                    el.click(timeout=3000)
                    page.wait_for_timeout(800)
                    return text
            except Exception as exc:  # a stale or covered element: try the next one
                logger.debug("bouton cookies ignoré : %s", exc)
    return None


def apply_control(page):
    """The « Postuler » link or button of an offer page (never a third-party
    sign-in such as « Postuler via LinkedIn »)."""
    for role in ("link", "button"):
        for el in page.get_by_role(role).all():
            try:
                text = (el.inner_text(timeout=300) or "").strip()
            except Exception as exc:
                logger.debug("élément illisible : %s", exc)
                continue
            if text and APPLY_RE.search(text) and not THIRD_PARTY_RE.search(text) and el.is_visible():
                return el
    return None
