// Backend URL. Overridden in production by setting window.__API_URL__ in
// index.html (to the deployed backend); defaults to the local dev server.
declare global {
  interface Window { __API_URL__?: string }
}
export const API = window.__API_URL__ || 'http://127.0.0.1:8000';
