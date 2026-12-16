/**
 * What the overview of an application asks for beyond the application itself, said once: the page draws from these numbers and
 * whoever sends the operator to it (`prefetch.ts`) reads the same, so the page arrives with them and not in loading shapes. A
 * module of its own, and not the overview's, because the wizard that hands over to it must not carry the overview with it.
 */

/** How many of the last lines the application printed the overview shows. */
export const OVERVIEW_LOG_LINES = 8;

/** The deployments the overview reads: the store keeps twenty, and the live one may be older than the newest five. */
export const OVERVIEW_HISTORY = 20;
