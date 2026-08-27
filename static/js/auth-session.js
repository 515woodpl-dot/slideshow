/**
 * Keeps the server-side session cookie in sync with Supabase's own
 * background token refresh, so an admin stays logged in for as long as the
 * tab stays open instead of being kicked out ~1 hour in (Supabase access
 * tokens are short-lived; supabase-js auto-refreshes them in the
 * background by default — we just need to relay the new token to Flask so
 * it can update the HttpOnly cookie it actually checks).
 *
 * Include this AFTER supabase-js and AFTER window.OCC_AUTH is defined:
 *   window.OCC_AUTH = { basePath, supabaseUrl, supabaseAnonKey };
 */
(function () {
  const cfg = window.OCC_AUTH;
  if (!cfg || !cfg.supabaseUrl || cfg.supabaseUrl.indexOf('YOUR-PROJECT-REF') !== -1) {
    return; // Supabase not configured yet — nothing to keep in sync.
  }
  if (typeof window.supabase === 'undefined' || !window.supabase.createClient) {
    console.warn('supabase-js failed to load — background session refresh is disabled for this page load.');
    return;
  }

  const supabase = window.supabase.createClient(cfg.supabaseUrl, cfg.supabaseAnonKey);
  window.__occSupabase = supabase; // exposed so page scripts can force a refresh on 401

  async function syncCookie(session) {
    if (!session) return;
    try {
      await fetch(`${cfg.basePath}/api/auth/session`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ access_token: session.access_token }),
      });
    } catch (e) { /* best-effort; next refresh cycle or page load will retry */ }
  }

  // Sync once on load using whatever session supabase-js already restored
  // from localStorage, then again every time it's silently refreshed.
  supabase.auth.getSession().then(({ data }) => syncCookie(data.session));

  supabase.auth.onAuthStateChange((event, session) => {
    if (event === 'TOKEN_REFRESHED' || event === 'SIGNED_IN') {
      syncCookie(session);
    }
    if (event === 'SIGNED_OUT') {
      window.location.href = `${cfg.basePath}/login`;
    }
  });

  // Exposed helper: if a fetch to our own API ever comes back 401 (cookie
  // expired faster than the background refresh caught it — e.g. laptop was
  // asleep), force an immediate refresh and hand back the new token so the
  // caller can retry once instead of just bouncing the admin to /login.
  window.occRefreshSession = async function () {
    const { data, error } = await supabase.auth.refreshSession();
    if (error || !data.session) return null;
    await syncCookie(data.session);
    return data.session;
  };
})();
