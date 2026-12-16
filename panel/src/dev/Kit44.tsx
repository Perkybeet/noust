import { useState } from "react";

import { HoldUntil } from "../components/page";
import { Button, Card, Skeleton } from "../components/ui";
import { DoDont, Item, Row, Section, Stage } from "./gallery";

/** The list that arrives: three rows of what is not well, or one, of the height each takes. */
function NotWell({ rows }: { rows: number }) {
  return (
    <Card padding="md" title="Not well">
      <ul className="flex flex-col gap-3 text-13 text-fg">
        {Array.from({ length: rows }, (_, index) => (
          <li key={index}>{["The firewall lets 3306 in", "A certificate expires in 11 days", "queue-worker is not running"][index]}</li>
        ))}
      </ul>
    </Card>
  );
}

/** What goes under it: an invitation, a card as tall as one sentence and a button. */
function Invitation() {
  return (
    <Card padding="md" title="Add a server">
      <p className="text-13 text-fg-muted">Noust can look after more than one machine.</p>
    </Card>
  );
}

/** The page of a list that loads: the skeleton of the list, then the list and what goes under it. */
function Page({ held, loaded }: { held: boolean; loaded: boolean }) {
  return (
    <div className="flex min-w-0 flex-col gap-4">
      {loaded ? <NotWell rows={3} /> : <Skeleton className="h-24 w-full rounded-card" />}
      {held ? (
        <HoldUntil ready={loaded}>
          <Invitation />
        </HoldUntil>
      ) : (
        <Invitation />
      )}
    </div>
  );
}

function Hold() {
  const [loaded, setLoaded] = useState(false);
  return (
    <Section
      id="k44-hold"
      title="What goes under something that loads"
      description="The piece under a list that is still arriving is drawn once the list has its height, and not before: drawn while the list is a skeleton it is pushed down the page when the answer comes (the invitation under what is not well, the dumps under the policy cards). The piece above keeps its own skeleton; this holds what is under it, and never takes back what it has drawn."
    >
      <Stage>
        <Row>
          <Item label="The answer arrives with the button">
            <Button
              variant="secondary"
              onClick={() => {
                setLoaded((was) => !was);
              }}
            >
              {loaded ? "Load again" : "Load the list"}
            </Button>
          </Item>
        </Row>
      </Stage>
      <DoDont
        rule="Hold what is under until what is above is ready"
        doThis={<Page held loaded={loaded} />}
        notThis={<Page held={false} loaded={loaded} />}
        why="Both pages are the same until the answer: on the left nothing is under the skeleton and the invitation appears under the list; on the right it stood there and the list pushed it down. Layout shift is measured on every page in both languages (layout-shift.spec.ts, spanish.spec.ts), and the piece is how a page that has something under a list keeps it at zero."
      />
    </Section>
  );
}

/** Components of 4.4: what the layout-shift gate asked of the pages that draw something under what they wait for. */
export function Kit44() {
  return <Hold />;
}
