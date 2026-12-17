export const API_BASE_URL = (
  import.meta.env.VITE_API_URL || 'http://localhost:8000'
).replace(/\/$/, '');

export async function fetchBackendHealth() {
  try {
    const res = await fetch(`${API_BASE_URL}/api/scores`, {
      credentials: 'include',
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    return {
      online: true,
      testsCount: Array.isArray(data.tests) ? data.tests.length : 0,
      tests: data.tests || [],
    };
  } catch (err) {
    return {
      online: false,
      error: err.message || String(err),
      testsCount: 0,
      tests: [],
    };
  }
}
