import { useQuery } from "@tanstack/react-query";

import { complianceQuery } from "../../../api/queries/compliance";

/** What the console knows of one control: whether it asks for more than the default, and which frameworks hold it on. */
export interface ControlState {
  /** Null until the server has answered, or when this person cannot read it: the page then draws what it drew before, and the server decides again. */
  on: boolean | null;
  /** The display names of the frameworks that are on and ask anything of the control; empty when the operator's own setting holds it. */
  frameworks: string[];
}

/**
 * One control of the compliance answer by its id (`GET /api/compliance`), the way every page that
 * behaves differently where a control is on asks it. The session's `security_profile` says only
 * whether an ENS framework is on, which decides nothing: a server with ISO/IEC 27001 alone asks
 * for restricted tokens and the terminal's limit, and one with ENS BASICA does not ask for the
 * assistant's flows. A text that blames a profile for what a control does was true on one server
 * and false on the next, so a page reads the control it is about.
 */
export function useControl(id: string): ControlState {
  const { data } = useQuery({
    ...complianceQuery(),
    select: (state): ControlState => {
      const control = state.controls.find((entry) => entry.id === id);
      if (control === undefined) return { on: null, frameworks: [] };
      const names = control.forced_by.map((held) => state.frameworks.find((framework) => framework.id === held)?.name ?? held);
      return { on: control.enabled, frameworks: names };
    },
  });
  return data ?? { on: null, frameworks: [] };
}

/** Whether a control is on; `whileUnknown` is what a page assumes until the server has said (the stricter reading where a form would otherwise ask for less). */
export function useControlOn(id: string, whileUnknown = false): boolean {
  return useControl(id).on ?? whileUnknown;
}
