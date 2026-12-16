import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { HoldUntil } from "./HoldUntil";

describe("HoldUntil: what goes under something that loads", () => {
  it("draws nothing under what is still loading, and draws it in the commit that says what is above has its height", () => {
    const { rerender } = render(
      <HoldUntil ready={false}>
        <p>The invitation</p>
      </HoldUntil>,
    );
    expect(screen.queryByText("The invitation")).not.toBeInTheDocument();

    rerender(
      <HoldUntil ready>
        <p>The invitation</p>
      </HoldUntil>,
    );
    // The same render that was told it is ready already has it: no frame in between, no effect to wait for.
    expect(screen.getByText("The invitation")).toBeInTheDocument();
  });

  it("holds the place with a fallback of the same height while it waits, when there is one", () => {
    const { rerender } = render(
      <HoldUntil ready={false} fallback={<div data-testid="shape" />}>
        <p>The dumps</p>
      </HoldUntil>,
    );
    expect(screen.getByTestId("shape")).toBeInTheDocument();
    expect(screen.queryByText("The dumps")).not.toBeInTheDocument();

    rerender(
      <HoldUntil ready fallback={<div data-testid="shape" />}>
        <p>The dumps</p>
      </HoldUntil>,
    );
    expect(screen.queryByTestId("shape")).not.toBeInTheDocument();
    expect(screen.getByText("The dumps")).toBeInTheDocument();
  });

  it("never takes back what it has drawn: a refresh of what is above does not make what is below blink out and in", () => {
    const { rerender } = render(
      <HoldUntil ready>
        <p>The invitation</p>
      </HoldUntil>,
    );
    rerender(
      <HoldUntil ready={false}>
        <p>The invitation</p>
      </HoldUntil>,
    );
    expect(screen.getByText("The invitation")).toBeInTheDocument();
  });

  it("draws at once what was ready from the first render", () => {
    render(
      <HoldUntil ready>
        <p>Already there</p>
      </HoldUntil>,
    );
    expect(screen.getByText("Already there")).toBeInTheDocument();
  });
});
