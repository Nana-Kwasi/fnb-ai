/**
 * Where the API lives.
 *
 * Its own module because every screen needs it and nothing else about App.jsx. While it
 * sat in App.jsx, a screen wanting the base URL had to import the application shell,
 * which is how a set of screens quietly becomes one file again.
 */
export const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";
