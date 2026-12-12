// Chat UI for the data platform assistant.
// Sign-in uses the OAuth 2.0 authorization code flow with PKCE against EntraID.
// The UI app registration must have the redirect URI on the "Single-page application"
// platform so the token endpoint allows the browser (CORS) call.
"use strict";

const TOKEN_KEY = "aigw.token";
const VERIFIER_KEY = "aigw.pkce.verifier";
const STATE_KEY = "aigw.pkce.state";

let settings = null;

function base64UrlEncode(bytes) {
  let binary = "";
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomString(byteCount) {
  const bytes = new Uint8Array(byteCount);
  crypto.getRandomValues(bytes);
  return base64UrlEncode(bytes);
}

async function codeChallenge(verifier) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64UrlEncode(new Uint8Array(digest));
}

function redirectUri() {
  return window.location.origin + "/";
}

function authorityUrl(path) {
  return `https://login.microsoftonline.com/${settings.tenantId}/oauth2/v2.0/${path}`;
}

function storedToken() {
  const raw = sessionStorage.getItem(TOKEN_KEY);
  if (!raw) {
    return null;
  }
  const token = JSON.parse(raw);
  // Treat the token as expired one minute early to avoid failures mid-request.
  if (Date.now() > token.expiresAt - 60000) {
    sessionStorage.removeItem(TOKEN_KEY);
    return null;
  }
  return token;
}

async function signIn() {
  const verifier = randomString(64);
  const state = randomString(16);
  sessionStorage.setItem(VERIFIER_KEY, verifier);
  sessionStorage.setItem(STATE_KEY, state);

  const params = new URLSearchParams({
    client_id: settings.clientId,
    response_type: "code",
    redirect_uri: redirectUri(),
    response_mode: "query",
    scope: `${settings.apiScope} openid profile`,
    state: state,
    code_challenge: await codeChallenge(verifier),
    code_challenge_method: "S256",
  });
  window.location.assign(`${authorityUrl("authorize")}?${params.toString()}`);
}

function signOut() {
  sessionStorage.removeItem(TOKEN_KEY);
  window.location.assign(redirectUri());
}

async function completeSignIn(params) {
  const expectedState = sessionStorage.getItem(STATE_KEY);
  const verifier = sessionStorage.getItem(VERIFIER_KEY);
  sessionStorage.removeItem(STATE_KEY);
  sessionStorage.removeItem(VERIFIER_KEY);
  window.history.replaceState({}, "", redirectUri());

  if (!expectedState || params.get("state") !== expectedState || !verifier) {
    throw new Error("Sign-in response did not match the request. Please sign in again.");
  }

  const body = new URLSearchParams({
    client_id: settings.clientId,
    grant_type: "authorization_code",
    code: params.get("code"),
    redirect_uri: redirectUri(),
    code_verifier: verifier,
    scope: `${settings.apiScope} openid profile`,
  });
  const response = await fetch(authorityUrl("token"), { method: "POST", body: body });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error_description || "Sign-in failed.");
  }

  let username = "";
  if (result.id_token) {
    username = decodeJwtPayload(result.id_token).preferred_username || "";
  }
  sessionStorage.setItem(TOKEN_KEY, JSON.stringify({
    accessToken: result.access_token,
    expiresAt: Date.now() + result.expires_in * 1000,
    username: username,
  }));
}

// Reads the claims of a token for display only; the API validates tokens itself.
function decodeJwtPayload(token) {
  const payload = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
  return JSON.parse(atob(payload));
}

function showSignedIn(token) {
  document.getElementById("username").textContent = token ? token.username : "local development";
  document.getElementById("sign-in").hidden = true;
  document.getElementById("sign-out").hidden = !token;
  document.getElementById("ask-form").hidden = false;
}

function showSignedOut() {
  document.getElementById("username").textContent = "";
  document.getElementById("sign-in").hidden = false;
  document.getElementById("sign-out").hidden = true;
  document.getElementById("ask-form").hidden = true;
}

function setStatus(text) {
  document.getElementById("status").textContent = text;
}

function addMessage(text, cssClass) {
  const element = document.createElement("div");
  element.className = `message ${cssClass}`;
  element.textContent = text;
  document.getElementById("conversation").appendChild(element);
  element.scrollIntoView({ behavior: "smooth", block: "end" });
  return element;
}

function addSources(messageElement, sources) {
  if (!sources.length) {
    return;
  }
  const list = document.createElement("div");
  list.className = "sources";
  list.appendChild(document.createTextNode("Sources: "));
  sources.forEach((source, position) => {
    const link = document.createElement("a");
    link.href = source.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = `[${source.index}] ${source.title}${source.heading ? " - " + source.heading : ""}`;
    list.appendChild(link);
    if (position < sources.length - 1) {
      list.appendChild(document.createTextNode("  "));
    }
  });
  messageElement.appendChild(list);
}

// Conversation state for the docs mode; the server is stateless and receives the last turns.
const MAX_HISTORY_TURNS = 6;
const MODES = {
  docs: {
    endpoint: "/api/ask",
    hint: "Ask how to use the data platform: access, onboarding, ClickHouse, StarRocks, Grafana, Iceberg. "
      + "Answers come only from documentation you are allowed to read.",
    placeholder: "How do I get read access to StarRocks for my team?",
  },
  sql: {
    endpoint: "/api/sql/ask",
    hint: "Ask a question about data in StarRocks. Queries run read-only with your own permissions; "
      + "always check the SQL shown with the answer.",
    placeholder: "What was the average order value per day last week?",
  },
};
let mode = "docs";
let history = [];

function setMode(newMode) {
  mode = newMode;
  history = [];
  document.getElementById("mode-docs").classList.toggle("active", mode === "docs");
  document.getElementById("mode-sql").classList.toggle("active", mode === "sql");
  document.getElementById("mode-docs").setAttribute("aria-selected", String(mode === "docs"));
  document.getElementById("mode-sql").setAttribute("aria-selected", String(mode === "sql"));
  document.getElementById("hint").textContent = MODES[mode].hint;
  document.getElementById("question").placeholder = MODES[mode].placeholder;
  document.getElementById("conversation").replaceChildren();
  setStatus("");
}

function authHeaders() {
  const headers = { "Content-Type": "application/json" };
  if (settings.authDisabled) {
    return headers;
  }
  const token = storedToken();
  if (!token) {
    return null;
  }
  headers.Authorization = `Bearer ${token.accessToken}`;
  return headers;
}

function addFeedback(messageElement, requestId) {
  const bar = document.createElement("div");
  bar.className = "feedback";
  [["Helpful", 1], ["Not helpful", -1]].forEach(([label, rating]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", async () => {
      const headers = authHeaders();
      if (!headers) {
        return;
      }
      const response = await fetch("/api/feedback", {
        method: "POST",
        headers: headers,
        body: JSON.stringify({ request_id: requestId, rating: rating }),
      });
      if (response.ok) {
        bar.querySelectorAll("button").forEach((other) => other.classList.remove("chosen"));
        button.classList.add("chosen");
        setStatus("Thanks for the feedback.");
      }
    });
    bar.appendChild(button);
  });
  messageElement.appendChild(bar);
}

function addSqlResult(messageElement, result) {
  result.queries.forEach((query) => {
    const pre = document.createElement("pre");
    pre.className = "sql";
    pre.textContent = query;
    messageElement.appendChild(pre);
  });
  if (!result.columns.length) {
    return;
  }
  const wrapper = document.createElement("div");
  wrapper.className = "result-table";
  const table = document.createElement("table");
  const headerRow = table.createTHead().insertRow();
  result.columns.forEach((column) => {
    const cell = document.createElement("th");
    cell.textContent = column;
    headerRow.appendChild(cell);
  });
  const body = table.createTBody();
  result.rows.forEach((row) => {
    const tableRow = body.insertRow();
    row.forEach((value) => {
      tableRow.insertCell().textContent = value === null ? "NULL" : String(value);
    });
  });
  wrapper.appendChild(table);
  if (result.truncated) {
    wrapper.appendChild(document.createTextNode("Only the first rows are shown."));
  }
  messageElement.appendChild(wrapper);
}

async function ask(event) {
  event.preventDefault();
  const questionInput = document.getElementById("question");
  const button = document.getElementById("ask-button");
  const question = questionInput.value.trim();
  if (!question) {
    return;
  }

  const headers = authHeaders();
  if (!headers) {
    showSignedOut();
    setStatus("Your session expired. Please sign in again.");
    return;
  }

  const requestBody = { question: question };
  if (mode === "docs") {
    requestBody.history = history.slice(-MAX_HISTORY_TURNS);
  }

  addMessage(question, "question");
  questionInput.value = "";
  button.disabled = true;
  setStatus(mode === "sql" ? "Exploring tables and running queries..." : "Thinking...");

  try {
    const response = await fetch(MODES[mode].endpoint, {
      method: "POST",
      headers: headers,
      body: JSON.stringify(requestBody),
    });
    const result = await response.json();
    if (response.status === 401) {
      sessionStorage.removeItem(TOKEN_KEY);
      showSignedOut();
      setStatus("Your session expired. Please sign in again.");
      return;
    }
    if (!response.ok) {
      addMessage(result.detail || "Something went wrong.", "blocked");
      setStatus("");
      return;
    }

    const answerElement = addMessage(result.answer, result.blocked ? "blocked" : "answer");
    if (mode === "docs") {
      addSources(answerElement, result.sources);
      history.push({ role: "user", content: question }, { role: "assistant", content: result.answer.slice(0, 4000) });
    } else {
      addSqlResult(answerElement, result);
    }
    if (!result.blocked) {
      addFeedback(answerElement, result.request_id);
    }
    setStatus(`Request id: ${result.request_id}`);
  } catch (error) {
    addMessage("The assistant could not be reached. Please try again.", "blocked");
    setStatus("");
  } finally {
    button.disabled = false;
  }
}

async function start() {
  document.getElementById("sign-in").addEventListener("click", signIn);
  document.getElementById("sign-out").addEventListener("click", signOut);
  document.getElementById("ask-form").addEventListener("submit", ask);
  document.getElementById("mode-docs").addEventListener("click", () => setMode("docs"));
  document.getElementById("mode-sql").addEventListener("click", () => setMode("sql"));
  document.getElementById("new-conversation").addEventListener("click", () => setMode(mode));

  settings = await (await fetch("/config")).json();
  document.getElementById("mode-sql").hidden = !settings.sqlEnabled;
  setMode("docs");
  if (settings.authDisabled) {
    showSignedIn(null);
    return;
  }

  const params = new URLSearchParams(window.location.search);
  if (params.has("error")) {
    window.history.replaceState({}, "", redirectUri());
    showSignedOut();
    setStatus(params.get("error_description") || "Sign-in failed.");
    return;
  }
  if (params.has("code")) {
    try {
      await completeSignIn(params);
    } catch (error) {
      showSignedOut();
      setStatus(error.message);
      return;
    }
  }

  const token = storedToken();
  if (token) {
    showSignedIn(token);
  } else {
    showSignedOut();
  }
}

start();
