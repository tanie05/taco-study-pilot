// Thin wrapper around the Flask backend API (backend/app/api/*.py).
import axios from "axios";

// Must match the frontend's own origin's hostname (both "localhost", not
// mixed with "127.0.0.1") for the login session cookie (see
// backend/app/services/auth.py) to be treated as same-site by the browser.
const baseURL = "http://localhost:5001";

// withCredentials so the session cookie is sent/received cross-origin
// (frontend on :5173, API on :5001) — paired with supports_credentials +
// an explicit origin in the backend's CORS config.
const api = axios.create({ baseURL, withCredentials: true });

// If any request comes back 401 (session expired, logged out in another
// tab), tell the app so it can show the login screen. Auth endpoints are
// excluded: a 401 there just means "wrong credentials / not logged in".
let unauthorizedHandler = null;
export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler;
}
api.interceptors.response.use(
  (res) => res,
  (error) => {
    const url = error.config?.url ?? "";
    if (error.response?.status === 401 && !url.startsWith("/auth/")) {
      unauthorizedHandler?.();
    }
    return Promise.reject(error);
  },
);

// ---- Auth ----
export function signup(email, password) {
  return api.post("/auth/signup", { email, password }).then((res) => res.data);
}

export function login(email, password) {
  return api.post("/auth/login", { email, password }).then((res) => res.data);
}

export function logout() {
  return api.post("/auth/logout").then((res) => res.data);
}

// Resolves with the logged-in user, or rejects with a 401 if nobody is.
export function getMe() {
  return api.get("/auth/me").then((res) => res.data);
}

// Uploads PDFs and starts async ingestion; backend returns a workspace_id to
// subscribe to via subscribeToWorkspaceEvents. Fails with 409 if the caller
// (user) already owns a workspace — see addFiles/deleteWorkspace.
export function uploadFiles(files) {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  return api.post("/upload", formData).then((res) => res.data);
}

// Adds more PDFs to an existing workspace (same topic) and re-runs the
// whole pipeline (topics are regenerated from the combined content).
export function addFiles(workspaceId, files) {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  return api.post(`/workspace/${workspaceId}/files`, formData).then((res) => res.data);
}

// Returns the caller's single workspace, if any (404 otherwise) — used on
// app load to restore state across reloads via the login session.
export function getMyWorkspace() {
  return api.get("/workspace/mine").then((res) => res.data);
}

// Permanently deletes a workspace and everything tied to it.
export function deleteWorkspace(workspaceId) {
  return api.delete(`/workspace/${workspaceId}`).then((res) => res.data);
}

// One-off status check. Prefer subscribeToWorkspaceEvents for live updates
// while a workspace's status is "processing".
export function getWorkspaceStatus(workspaceId) {
  return api.get(`/workspace/${workspaceId}/status`).then((res) => res.data);
}

// Streams ingestion progress via SSE instead of polling getWorkspaceStatus
// in a loop. Each event payload looks like:
//   { stage: "extracting" | "embedding" | "generating_topics" | "ready" | "failed",
//     message: string | null, error: string | null }
// Returns an unsubscribe function that closes the underlying connection.
export function subscribeToWorkspaceEvents(workspaceId, { onEvent, onError }) {
  // withCredentials so the SSE connection also carries the session cookie.
  const source = new EventSource(`${baseURL}/workspace/${workspaceId}/events`, {
    withCredentials: true,
  });

  source.onmessage = (event) => {
    try {
      onEvent(JSON.parse(event.data));
    } catch {
      // Malformed payload; ignore and wait for the next event.
    }
  };

  source.onerror = (event) => {
    onError?.(event);
  };

  return () => source.close();
}

// Available once the workspace is "ready".
export function getTopics(workspaceId) {
  return api.get(`/workspace/${workspaceId}/topics`).then((res) => res.data);
}

// RAG chat: answers are grounded in the workspace's uploaded documents.
// Pass conversationId to continue a conversation; omit it to start a new one.
// Returns immediately with { message_id, user_message_id, conversation_id };
// message_id is the assistant message that will hold the answer — the answer
// is produced in the background, follow it with subscribeToChatEvents.
export function sendChatMessage(workspaceId, message, conversationId) {
  return api
    .post("/chat", { workspace_id: workspaceId, message, conversation_id: conversationId })
    .then((res) => res.data);
}

// A workspace's conversations, most recently active first:
// [{ id, title, created_at, updated_at }]
export function listConversations(workspaceId) {
  return api
    .get("/conversations", { params: { workspace_id: workspaceId } })
    .then((res) => res.data.conversations);
}

// Messages of one conversation, oldest first. Each is
//   { id, role: "user" | "assistant", content, status, sources, error, created_at }
// An assistant message whose status isn't "ready"/"failed" is still being
// answered — follow it with subscribeToChatEvents(message.id).
// `before` (an ISO timestamp) loads the page of older messages.
export function getConversationMessages(conversationId, { limit, before } = {}) {
  return api
    .get(`/conversations/${conversationId}/messages`, { params: { limit, before } })
    .then((res) => res.data.messages);
}

// Streams one chat answer's progress via SSE. Each event payload:
//   { stage: "queued" | "retrieving" | "generating" | "ready" | "failed",
//     message: string | null, error: string | null,
//     answer?: string, sources?: [...] }   // answer/sources only on "ready"
// Returns an unsubscribe function.
export function subscribeToChatEvents(messageId, { onEvent, onError }) {
  const source = new EventSource(`${baseURL}/chat/${messageId}/events`, {
    withCredentials: true,
  });

  source.onmessage = (event) => {
    try {
      onEvent(JSON.parse(event.data));
    } catch {
      // Malformed payload; ignore and wait for the next event.
    }
  };

  source.onerror = (event) => {
    onError?.(event);
  };

  return () => source.close();
}

// Generates flashcards for a topic on demand (not precomputed).
export function generateFlashcards(topicId) {
  return api.post(`/topics/${topicId}/generate`).then((res) => res.data);
}
