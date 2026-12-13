// "Candidatures" — the dossiers apply.prepare wrote (applications table,
// ADR-015), owner only. Each one shows what the decision needs: the summary
// (company fact, gaps, channel), the CV and the letter exactly as generated.
// « Postuler » is the human gesture: it validates THESE files (files_hash) and
// nothing else; nothing is sent from here (the submitters come later).

import { esc, icon, fmtDate, parseUtc, relTime } from "../format.js";
import { store } from "../store.js";
import { scorePill, zoneChip, toast } from "../ui.js";
import { fetchApplications, fetchApplication, fetchApplicationDoc, postApprove, postIgnore, postSent, isStatic } from "../api.js";

let root;
let ctx;
let items = []; // ApplicationSummary[]
let selected = null; // job_id
let detail = null; // ApplicationDetail of `selected`
let docTab = "cv";
let armed = false; // « Postuler » clicked once, waiting for the confirmation
let armTimer = null;
let loading = false;
let sendForm = false; // « Marquer comme envoyée » form open

// Display order: what waits for a decision first, then the rest of the life
// of a candidature, the closed ones last.
const STATUS = {
  en_attente: { label: "À décider", tone: "maybe", icon: "i-question" },
  a_completer: { label: "À compléter", tone: "warn", icon: "i-alert" },
  validee: { label: "Validées", tone: "yes", icon: "i-heart" },
  envoyee: { label: "Envoyées", tone: "yes", icon: "i-arrow" },
  erreur: { label: "En erreur", tone: "no", icon: "i-alert" },
  brouillon: { label: "Brouillons", tone: "muted", icon: "i-brief" },
  ignoree: { label: "Ignorées", tone: "muted", icon: "i-x" },
};
const ORDER = Object.keys(STATUS);
const RESPONSES = { aucune: "", automatique: "accusé de réception", entretien: "entretien", test: "test", refus: "refus", offre: "offre" };

export function mount(el, context) {
  root = el;
  ctx = context;
  root.addEventListener("click", onClick);
  root.addEventListener("submit", onSubmit);
  window.addEventListener("resize", fitFrame);
}

export async function enter(params = {}) {
  if (!store.loaded) return;
  if (!store.owner) return renderLocked();
  const wanted = params.id ? Number(params.id) : null;
  await load(wanted);
}

export function render() {
  enter();
}

async function load(wanted = selected) {
  loading = true;
  renderShell();
  try {
    items = await fetchApplications();
  } catch (err) {
    loading = false;
    if (err.status === 401) return renderLocked();
    root.innerHTML = `<p class="alert-strip">${icon("i-alert")}<span>Impossible de charger les candidatures (${esc(err.message)}).</span></p>`;
    return;
  }
  loading = false;
  items.sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || (b.score ?? -1) - (a.score ?? -1));
  const keep = items.find((a) => a.job_id === wanted) ?? items.find((a) => a.status === "en_attente") ?? items[0];
  await select(keep ? keep.job_id : null);
}

async function select(id) {
  selected = id;
  detail = null;
  sendForm = false;
  disarm();
  renderShell();
  if (id === null) return;
  try {
    detail = await fetchApplication(id);
  } catch (err) {
    toast(`Candidature ${id} illisible (${esc(err.message)}).`);
    return;
  }
  if (selected !== id) return; // another one was clicked meanwhile
  renderShell();
  showDoc(docTab);
}

// ---------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------

function renderLocked() {
  root.innerHTML = `
    <header class="page-head reveal">
      <div><p class="kicker">Tes dossiers</p><h1 class="page-title">Candidatures</h1></div>
    </header>
    <div class="empty-state empty-state--big reveal" style="--d:1">
      ${icon("i-lock", "empty-state__lock")}
      <h3>Réservé au propriétaire.</h3>
      ${isStatic
        ? "<p>Les dossiers de candidature (CV, lettre) sont personnels : ils ne figurent pas sur cette démo publique.</p>"
        : `<p>Les dossiers de candidature (CV, lettre) sont personnels : déverrouille le mode propriétaire pour les voir.</p>
      <button type="button" class="btn btn--primary" data-unlock>${icon("i-lock")}Déverrouiller</button>`}
    </div>`;
}

function renderShell() {
  const waiting = items.filter((a) => a.status === "en_attente").length;
  root.innerHTML = `
    <header class="page-head reveal">
      <div>
        <p class="kicker">Tes dossiers</p>
        <h1 class="page-title">Candidatures <span class="page-title__count">${items.length}</span></h1>
      </div>
      <div class="page-head__side">
        <p class="page-lede">${waiting ? `<b>${waiting} dossier${waiting > 1 ? "s" : ""} à décider.</b> ` : ""}Relis le CV et la lettre, puis « Postuler » valide ces fichiers-là. Rien ne part d'ici : l'envoi reste à faire, et une offre régénérée demande une nouvelle validation.</p>
      </div>
    </header>
    ${loading && !items.length ? `<p class="apps__loading">Chargement des dossiers…</p>` : items.length === 0 ? emptyState() : `
    <div class="apps reveal" style="--d:1">
      <nav class="apps__list" aria-label="Candidatures">${listHtml()}</nav>
      <article class="apps__detail" aria-live="polite">${detailHtml()}</article>
    </div>`}`;
}

function emptyState() {
  return `
    <div class="empty-state empty-state--big reveal" style="--d:1">
      ${icon("i-brief", "empty-state__lock")}
      <h3>Aucun dossier préparé.</h3>
      <p>Les dossiers se préparent sur le PC du candidat : <code>python -m apply.prepare --pending</code>.</p>
    </div>`;
}

function listHtml() {
  return ORDER.filter((s) => items.some((a) => a.status === s)).map((s) => {
    const group = items.filter((a) => a.status === s);
    const m = STATUS[s];
    return `
      <section class="apps__group apps__group--${m.tone}">
        <h2 class="apps__group-head">${icon(m.icon)}${m.label}<span>${group.length}</span></h2>
        <ol>${group.map((a) => `
          <li><button type="button" class="apps__item ${a.job_id === selected ? "is-active" : ""}" data-app="${a.job_id}" aria-current="${a.job_id === selected}">
            ${scorePill(a.score)}
            <span class="apps__item-main"><b>${esc(a.title)}</b><small>${esc(a.company || "entreprise non précisée")}${a.location ? ` · ${esc(a.location)}` : ""}</small></span>
            ${a.offer_archived ? `<span class="chip chip--warn" title="Plus vue par les scrapers">archivée</span>` : ""}
          </button></li>`).join("")}
        </ol>
      </section>`;
  }).join("");
}

function detailHtml() {
  const a = items.find((x) => x.job_id === selected);
  if (!a) return "";
  const m = STATUS[a.status] ?? { label: a.status, tone: "muted" };
  const prepared = parseUtc(a.prepared_at);
  const approved = parseUtc(a.approved_at);
  const response = RESPONSES[a.response];
  return `
    <header class="apps__head">
      <div class="chips">
        <span class="chip apps__status apps__status--${m.tone}">${esc(m.label.replace(/s$/, ""))}</span>
        ${zoneChip(a.geography_zone)}
        ${a.channel ? `<span class="chip chip--ghost">${icon("i-source")}${esc(a.channel)}${a.ats ? ` · ${esc(a.ats)}` : ""}</span>` : ""}
        ${a.lang ? `<span class="chip chip--ghost">${esc(a.lang.toUpperCase())}</span>` : ""}
        ${response ? `<span class="chip chip--zone">réponse : ${esc(response)}</span>` : ""}
      </div>
      <h2 class="apps__title">${esc(a.title)}</h2>
      <p class="apps__company">${esc(a.company || "entreprise non précisée")}${a.location ? ` · ${esc(a.location)}` : ""}
        · <a href="${esc(a.url)}" target="_blank" rel="noopener">Voir l'offre ${icon("i-external")}</a>
        · <button type="button" class="btn btn--text" data-open-offer="${a.job_id}">Analyse</button></p>
      <p class="apps__when">${prepared ? `Préparé ${relTime(prepared)} (${fmtDate(prepared, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })})` : ""}
        ${approved ? ` · validé ${relTime(approved)} via ${esc(a.approved_via)}` : ""}</p>
    </header>
    ${actionsHtml(a)}
    ${a.status === "envoyee" ? sentHtml(a) : ""}
    ${a.notes ? `<p class="alert-strip">${icon("i-alert")}<span>${esc(a.notes)}</span></p>` : ""}
    ${!detail ? `<p class="apps__loading">Chargement du dossier…</p>` : detail.notif_markdown ? `<section class="apps__notif">${notifHtml(detail.notif_markdown)}</section>` : ""}
    ${a.files_hash ? `
    <section class="apps__docs">
      <div class="apps__tabs" role="tablist">
        <button type="button" role="tab" class="apps__tab ${docTab === "cv" ? "is-active" : ""}" aria-selected="${docTab === "cv"}" data-doc="cv">CV</button>
        <button type="button" role="tab" class="apps__tab ${docTab === "lettre" ? "is-active" : ""}" aria-selected="${docTab === "lettre"}" data-doc="lettre">Lettre</button>
        <span class="apps__hash" title="Empreinte des PDF validés par « Postuler »">${esc(a.files_hash.slice(0, 12))}</span>
      </div>
      <div class="apps__paper"><iframe class="apps__frame" title="Aperçu" sandbox="allow-same-origin" referrerpolicy="no-referrer"></iframe></div>
      <p class="apps__fineprint">Aperçu HTML du dossier ; les PDF identiques sont sur le PC (<code>applications/${a.job_id}/</code>).</p>
    </section>` : ""}
    ${detail?.trace?.length ? traceHtml(detail.trace) : ""}`;
}

function actionsHtml(a) {
  const canApprove = a.status === "en_attente" && a.files_hash;
  const canIgnore = ["brouillon", "en_attente", "validee", "a_completer", "erreur"].includes(a.status);
  const canSend = ["validee", "a_completer"].includes(a.status);
  if (!canApprove && !canIgnore) return "";
  if (canSend && sendForm) return sendFormHtml(a);
  return `
    <div class="apps__actions">
      ${canApprove ? `<button type="button" class="btn btn--primary ${armed ? "is-armed" : ""}" data-approve ${detail ? "" : "disabled"}>
        ${icon("i-heart")}${armed ? "Confirmer : valider ce CV et cette lettre" : "Postuler"}</button>` : ""}
      ${canSend ? `<a class="btn btn--ghost" href="${esc(a.destination || a.url)}" target="_blank" rel="noopener">${icon("i-external")}Candidater sur le site</a>
        <button type="button" class="btn btn--primary" data-send-open>${icon("i-arrow")}Marquer comme envoyée</button>` : ""}
      ${canIgnore ? `<button type="button" class="btn btn--ghost" data-ignore>${icon("i-x")}Ignorer</button>` : ""}
      ${canSend ? `<p class="apps__hint">Rien n'est parti : l'envoi n'est pas encore automatisé. Envoie les PDF de <code>applications/${a.job_id}/</code> toi-même, puis marque la candidature envoyée.</p>` : ""}
    </div>`;
}

// The candidate applied themself: what proves it (ADR-015, « envoyee exige
// une preuve ») and the day, today by default.
function sendFormHtml(a) {
  const today = localDay(new Date());
  const from = a.prepared_at ? localDay(parseUtc(a.prepared_at)) : "";
  return `
    <form class="apps__send" data-send-form>
      <label for="send-proof">Ce qui prouve l'envoi</label>
      <textarea id="send-proof" name="proof" rows="3" minlength="5" maxlength="1000" required
        placeholder="Mail de confirmation reçu le 29/11 de noreply@…, référence 12345"></textarea>
      <div class="apps__send-row">
        <label>Envoyée le <input type="date" name="day" value="${today}" max="${today}" ${from ? `min="${from}"` : ""} required></label>
        <button type="submit" class="btn btn--primary">${icon("i-arrow")}Enregistrer l'envoi</button>
        <button type="button" class="btn btn--ghost" data-send-cancel>Annuler</button>
      </div>
    </form>`;
}

const localDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

function sentHtml(a) {
  const sent = parseUtc(a.submitted_at);
  const proof = detail?.proof;
  return `
    <section class="apps__sent">
      <p>${icon("i-arrow")}<b>Envoyée${sent ? ` le ${fmtDate(sent, { day: "numeric", month: "long", year: "numeric" })}` : ""}</b>${proof?.mode === "manuel" ? " par toi" : ""}.</p>
      ${proof?.declaration ? `<p class="apps__proof">Preuve : ${esc(proof.declaration)}</p>` : ""}
    </section>`;
}

// The notification is Markdown written by apply/prepare.py (headings, lists,
// one link). Everything is escaped first; only that small subset is styled.
function notifHtml(md) {
  if (!md) return "";
  const out = [];
  let list = false;
  for (const raw of md.split("\n")) {
    const line = esc(raw);
    const isItem = line.startsWith("- ");
    if (list && !isItem) { out.push("</ul>"); list = false; }
    if (line.startsWith("# ")) continue; // the title is already in the header
    if (line.startsWith("## ")) out.push(`<h3>${line.slice(3)}</h3>`);
    else if (isItem) { if (!list) { out.push("<ul>"); list = true; } out.push(`<li>${line.slice(2)}</li>`); }
    else if (line.trim()) out.push(`<p>${line.replace(/^(Offre : )(https?:\/\/\S+)$/, (_, k, u) => `${k}<a href="${u}" target="_blank" rel="noopener">${u}</a>`)}</p>`);
  }
  if (list) out.push("</ul>");
  return out.join("");
}

const EVENTS = { dossier_prepare: "dossier préparé", dossier_echec: "échec de préparation", validation: "validé", ignoree: "ignoré", envoi_manuel: "envoyé (déclaré)" };

function traceHtml(trace) {
  return `
    <details class="apps__trace">
      <summary>Historique (${trace.length})</summary>
      <ol>${trace.slice().reverse().map((e) => {
        const at = parseUtc(e.at);
        const extra = e.via ? ` via ${esc(e.via)}` : e.model ? ` · ${esc(e.model)}` : "";
        const dropped = e.validation_annulee ? " · validation précédente annulée" : "";
        return `<li><time>${at ? fmtDate(at, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : ""}</time>${esc(EVENTS[e.event] ?? e.event)}${extra}${dropped}</li>`;
      }).join("")}</ol>
    </details>`;
}

// The generated page is shown at A4 width, scaled to the column. The frame
// runs no script (sandbox without allow-scripts, and the API's CSP forbids
// them too); allow-same-origin only lets this page measure its height.
const A4_PX = 794;
const SCREEN_CSS = "<style>html{background:#fff}body{width:184mm;margin:12mm auto;padding:0}</style>";

async function showDoc(doc) {
  docTab = doc;
  const frame = root.querySelector(".apps__frame");
  if (!frame || selected === null) return;
  const id = selected;
  try {
    const html = await fetchApplicationDoc(id, doc);
    if (selected !== id || docTab !== doc) return;
    frame.onload = fitFrame;
    frame.srcdoc = html.includes("</head>") ? html.replace("</head>", `${SCREEN_CSS}</head>`) : SCREEN_CSS + html;
  } catch (err) {
    frame.srcdoc = `<p style="font:14px sans-serif;padding:1rem">Document indisponible (${esc(err.message)}).</p>`;
  }
}

function fitFrame() {
  const frame = root?.querySelector(".apps__frame");
  if (!frame) return;
  const paper = frame.parentElement;
  const scale = Math.min(1, paper.clientWidth / A4_PX);
  const height = frame.contentDocument?.documentElement?.scrollHeight || 1123;
  frame.style.width = `${A4_PX}px`;
  frame.style.height = `${height}px`;
  frame.style.transform = `scale(${scale})`;
  paper.style.height = `${Math.ceil(height * scale)}px`;
}

// ---------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------

function disarm() {
  armed = false;
  clearTimeout(armTimer);
}

async function onClick(e) {
  if (e.target.closest("[data-unlock]")) return ctx.unlock();
  const item = e.target.closest("[data-app]");
  if (item) {
    const id = Number(item.dataset.app);
    ctx.go("candidatures", { id });
    return;
  }
  const tab = e.target.closest("[data-doc]");
  if (tab) {
    docTab = tab.dataset.doc;
    root.querySelectorAll(".apps__tab").forEach((t) => {
      t.classList.toggle("is-active", t === tab);
      t.setAttribute("aria-selected", String(t === tab));
    });
    return showDoc(docTab);
  }
  const offer = e.target.closest("[data-open-offer]");
  if (offer) return ctx.openOffer(Number(offer.dataset.openOffer));
  if (e.target.closest("[data-approve]")) return approveClick();
  if (e.target.closest("[data-send-open]")) {
    sendForm = true;
    rerenderActions();
    return root.querySelector("#send-proof")?.focus();
  }
  if (e.target.closest("[data-send-cancel]")) {
    sendForm = false;
    return rerenderActions();
  }
  if (e.target.closest("[data-ignore]")) return ignoreClick();
}

// Two clicks, on purpose: the first arms the button, the second validates.
// A stray click never approves a dossier.
async function approveClick() {
  if (!detail) return;
  if (!armed) {
    armed = true;
    rerenderActions();
    armTimer = setTimeout(() => { armed = false; rerenderActions(); }, 5000);
    return;
  }
  disarm();
  const id = detail.job_id;
  try {
    await postApprove(id, detail.files_hash);
    toast("Dossier validé. Rien n'est envoyé automatiquement pour l'instant.");
  } catch (err) {
    if (err.status === 409) toast("Ce dossier a changé depuis son affichage : rechargé, relis-le avant de valider.", { timeout: 6000 });
    else toast(`Validation impossible (${esc(err.message)}).`);
  }
  await load(id);
}

async function onSubmit(e) {
  const form = e.target.closest("[data-send-form]");
  if (!form) return;
  e.preventDefault();
  const a = items.find((x) => x.job_id === selected);
  if (!a) return;
  const proof = form.proof.value.trim();
  const day = form.day.value;
  form.querySelector("[type=submit]").disabled = true;
  try {
    await postSent(a.job_id, proof, day === localDay(new Date()) ? null : day);
    sendForm = false;
    toast(`Candidature marquée envoyée : ${esc(a.title)}.`);
  } catch (err) {
    form.querySelector("[type=submit]").disabled = false;
    if (err.status === 422) return toast("Preuve trop courte, ou date hors de la période du dossier.", { timeout: 6000 });
    toast(err.status === 409 ? "Cette candidature ne peut plus être marquée envoyée : rechargée." : `Enregistrement impossible (${esc(err.message)}).`, { timeout: 6000 });
  }
  await load(a.job_id);
}

async function ignoreClick() {
  const a = items.find((x) => x.job_id === selected);
  if (!a) return;
  disarm();
  try {
    await postIgnore(a.job_id);
    toast(`Candidature ignorée : ${esc(a.title)}.`);
  } catch (err) {
    toast(`Impossible d'ignorer (${esc(err.message)}).`);
  }
  await load(a.job_id);
}

function rerenderActions() {
  const a = items.find((x) => x.job_id === selected);
  const box = root.querySelector(".apps__actions, .apps__send");
  if (!a || !box) return;
  box.outerHTML = actionsHtml(a);
}

