/**
 * Who acted in the audit log, in words. Its own module and not `data.ts`: the audit route reads its filters from
 * `data.ts` with the first page (`validateSearch`), and what that imports is in the first load, which Activity's words
 * and the roles are not.
 */

import type { AuditEntry } from "../../api/queries/audit";
import type { T } from "../../i18n";
import { describeActor, describeWho } from "../activity/data";
import type { ActorWords } from "../activity/data";
import { roleLabel } from "../settings/accounts/roles";

/**
 * Who acted, in the words Activity uses for the same credential (item 152): the access token is "The access token"
 * here as there, a person is their name, a token is `Token "ci"`. `raw` is what the server recorded.
 */
export function actorWordsOf(t: T, entry: Pick<AuditEntry, "actor" | "who">): ActorWords {
  return entry.who !== null && entry.who !== undefined ? describeWho(t, entry.who, entry.actor) : describeActor(t, entry.actor);
}

/** How the access token holds the console (`compat`, `break_glass`, `recovery`), said as what it means; null for a word that is none of them. */
function grantWords(t: T, role: string): string | null {
  return role === "compat" || role === "break_glass" || role === "recovery" ? t(`audit.grant.${role}`) : null;
}

/**
 * The role line under the actor. The events of the access token carry the way it holds the console (`break_glass`,
 * `recovery`, `compat`) where an account carries its role: said as what it means, never as the word the server wrote.
 */
export function actorRoleWords(t: T, entry: Pick<AuditEntry, "who">): string | null {
  const role = entry.who?.role;
  if (role === undefined || role === null || role === "") return null;
  if (entry.who?.kind === "master") return grantWords(t, role) ?? roleLabel(t, role);
  return roleLabel(t, role);
}

/**
 * The access token as the one who asked or decided (Approvals): the name Activity and the audit trail give it, and how it holds
 * the console beside it when that is known. One credential, one name: what the server recorded (`master`, `break_glass`) stays
 * in the record, and is never the words.
 */
export function accessTokenWords(t: T, role: string | null | undefined): string {
  const name = t("activity.actor.masterToken");
  const grant = role === undefined || role === null || role === "" ? null : grantWords(t, role);
  return grant === null ? name : t("approvals.fields.actorWithRole", { name, role: grant });
}
