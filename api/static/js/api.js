// Thin fetch wrappers over the FastAPI endpoints (api/main.py). No logic here.

// The owner token (OWNER_TOKEN, see api/main.py) is kept in this browser
// only and sent with every request, so the API can tell the owner (verdicts,
// analyses) from a visitor (public view).
const TOKEN_KEY = "ja-owner-token";

export function ownerToken() {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setOwnerToken(token) {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {}
}

async function request(method, url, body, token = ownerToken()) {
  const headers = {};
  if (body) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(url, { method, headers, body: body ? JSON.stringify(body) : undefined });
  if (!res.ok) {
    const err = new Error(`${method} ${url} -> ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export const fetchOffers = () => request("GET", "/offers");
export const fetchOffer = (id) => request("GET", `/offers/${id}`);
export const fetchHealth = () => request("GET", "/health").catch(() => null);
export const postVerdict = (id, verdict) => request("POST", `/offers/${id}/verdict`, { verdict });
// Whether `token` (default: the stored one) is the owner's.
export const fetchOwner = (token) => request("GET", "/owner", undefined, token).then((r) => r.owner).catch(() => false);

// Candidatures (owner only, ADR-015). Approving sends back the files_hash of
// the dossier shown: the API refuses (409) if it was regenerated since.
export const fetchApplications = () => request("GET", "/applications");
export const fetchApplication = (id) => request("GET", `/applications/${id}`);
export const postApprove = (id, filesHash) => request("POST", `/applications/${id}/approve`, { files_hash: filesHash });
export const postIgnore = (id) => request("POST", `/applications/${id}/ignore`);
// The owner applied themself: what proves it, and the day if not today.
export const postSent = (id, proofNote, submittedOn) =>
  request("POST", `/applications/${id}/sent`, { proof_note: proofNote, submitted_on: submittedOn || null });
// The CV / letter as HTML, fetched with the token (an <iframe src> could not
// send it) and shown through srcdoc.
export async function fetchApplicationDoc(id, doc) {
  const token = ownerToken();
  const res = await fetch(`/applications/${id}/${doc}.html`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) {
    const err = new Error(`GET ${doc}.html -> ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.text();
}
