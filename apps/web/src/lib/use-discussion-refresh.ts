import { useEffect } from "react";

// Contest times and enrollment can change while a discussion stays open.
export function useDiscussionRefresh(refresh: (background: boolean) => Promise<void>, enabled: boolean) {
  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let timer: number;
    let generation = 0;
    const schedule = () => {
      timer = window.setTimeout(check, 5000);
    };
    const check = async () => {
      window.clearTimeout(timer);
      const current = ++generation;
      if (document.visibilityState === "visible") await refresh(true);
      if (!stopped && current === generation) schedule();
    };
    schedule();
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [enabled, refresh]);
}
