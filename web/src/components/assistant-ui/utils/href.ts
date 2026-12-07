/** URL helpers for attachment/file elements (assistant-ui shim). */

/** Extracts a display hostname from an absolute URL; empty for local/data URLs. */
export function hostOf(href?: string): string | undefined {
  if (!href) return undefined;
  try {
    const url = new URL(href);
    return url.hostname || undefined;
  } catch {
    return undefined;
  }
}

/** Returns a safe, absolute http(s) href; undefined for anything else. */
export function safeHref(href?: string): string | undefined {
  if (!href) return undefined;
  try {
    const url = new URL(href);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : undefined;
  } catch {
    return undefined;
  }
}

/** Whether a media element can preload the given source (http(s)/blob/data),
 * restricted to the allowed media origins when provided (assistant-ui shim). */
export function canPreload(href?: string, mediaOrigins?: readonly string[]): boolean {
  if (!href) return false;
  if (!/^(https?:|blob:|data:)/.test(href)) return false;
  if (!mediaOrigins || mediaOrigins.length === 0) return true;
  try {
    const origin = new URL(href, "https://placeholder.local").origin;
    return mediaOrigins.some((allowed) => allowed === origin);
  } catch {
    return false;
  }
}
