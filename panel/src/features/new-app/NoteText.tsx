import { ExternalLink } from "../../components/ui/ExternalLink";
import { TextLink } from "../../components/ui/TextLink";
import { useT } from "../../i18n";
import { noteParts } from "./recipe";
import type { NotePart } from "./recipe";

/** What a name stands for before the application exists (`<domain>` on the recipe's own page): it has no page to open yet. */
const NOT_A_NAME = /^[<{]/;

/**
 * A sentence the server wrote (a recipe's note), with every address in it a link: plain text
 * and anchors built as elements, never an HTML string. Where it says to run a command for what the console shows on a page
 * (the application's variables), the page is the way: a link when the application exists, its name when it does not yet.
 */
export function NoteText({ note }: { note: string }) {
  const t = useT();
  const draw = (part: NotePart, index: number) => {
    switch (part.kind) {
      case "link":
        return <ExternalLink key={index} href={part.href} inline unlinked="text" />;
      case "variables": {
        const page = t("nav.appTabs.environment.label");
        return (
          <span key={index}>
            {t.rich("newApp.notes.seeIn", {
              page: NOT_A_NAME.test(part.domain) ? (
                <span className="font-medium">{page}</span>
              ) : (
                <TextLink to="/apps/$domain/environment" params={{ domain: part.domain }}>
                  {page}
                </TextLink>
              ),
            })}
          </span>
        );
      }
      case "secretsHidden":
        return <span key={index}>{t("newApp.notes.secretsHidden")}</span>;
      case "text":
        return <span key={index}>{part.text}</span>;
    }
  };
  return <>{noteParts(note).map(draw)}</>;
}
