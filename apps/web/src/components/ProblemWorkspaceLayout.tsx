"use client";

import { useState, type ReactNode } from "react";

import { AppleSegmentedControl } from "@/components/ui/ApplePrimitives";

interface ProblemWorkspaceLayoutProps {
  mode: "practice" | "contest";
  details: ReactNode;
  editor: ReactNode;
  children?: ReactNode;
}

export function ProblemWorkspaceLayout({
  mode,
  details,
  editor,
  children,
}: ProblemWorkspaceLayoutProps) {
  const [pane, setPane] = useState<"details" | "editor">("details");
  const contest = mode === "contest";

  return (
    <div
      data-testid={contest ? "contest-problem-view" : "problem-detail-view"}
      className="flex h-[calc(100dvh-4rem)] min-h-[460px] w-full min-w-0 flex-col overflow-hidden bg-[var(--apple-canvas)] lg:grid lg:h-full lg:min-h-0 lg:grid-cols-[minmax(300px,45%)_minmax(0,1fr)]"
    >
      <div className="flex shrink-0 justify-center border-b border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-4 py-2 lg:hidden">
        <AppleSegmentedControl
          className="w-full max-w-md [&>button]:flex-1"
          ariaLabel="编程视图"
          layoutId="problem-workspace-pane"
          options={[
            { value: "details", label: "查看题目" },
            { value: "editor", label: "编写代码" },
          ]}
          value={pane}
          onChange={setPane}
        />
      </div>
      <section
        aria-label={contest ? "比赛题目描述" : "题目详情"}
        className={`min-h-0 min-w-0 flex-1 flex-col gap-3.5 overflow-x-hidden overflow-y-auto px-4 pt-4 pb-8 sm:px-5 lg:flex lg:border-r lg:border-[var(--apple-glass-border)] [&>*]:shrink-0 ${pane === "details" ? "flex" : "hidden"}`}
      >
        {details}
      </section>
      <section
        aria-label={contest ? "比赛代码编辑器" : "在线编程区"}
        className={`min-h-0 min-w-0 flex-1 flex-col overflow-auto bg-[var(--apple-surface)] lg:flex lg:overflow-hidden ${pane === "editor" ? "flex" : "hidden"}`}
      >
        {editor}
      </section>
      {children}
    </div>
  );
}
