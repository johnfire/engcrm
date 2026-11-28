// Route params arrive from engcrm:// links, which any app or web page can open, so they are
// untrusted input. Parse them here, at the boundary, before they reach a request path.

const RECORD_ID = /^[1-9][0-9]{0,9}$/;

/** A record id from a route or deep link: a plain positive whole number, else null.
 * Number() alone would turn "1e3" into 1000, "0x10" into 16 and "" into 0. */
export function routeId(value: string | string[] | undefined): number | null {
  const raw = Array.isArray(value) ? value[0] : value;
  return raw !== undefined && RECORD_ID.test(raw) ? Number(raw) : null;
}

const TRAVERSAL = /(^|\/)\.{1,2}(\/|$)|%2e|%2f|%5c|\\/i;

/** True when a request URL could leave the intended API path: dot segments, encoded dots or
 * slashes, backslashes, or an absolute / protocol-relative URL (axios would send that, with
 * the bearer token, to another host). Only the path is checked; the query may hold dots. */
export function unsafeApiPath(url: string): boolean {
  if (/^[a-z][a-z0-9+.-]*:/i.test(url) || url.startsWith("//")) return true;
  const path = url.split(/[?#]/, 1)[0];
  return TRAVERSAL.test(path);
}
