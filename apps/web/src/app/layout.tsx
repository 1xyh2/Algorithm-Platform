import type { Metadata } from "next";
import type { ReactNode } from "react";
import "katex/dist/katex.min.css";

import { ThemeProvider } from "@/components/ui/ThemeProvider";
import "./globals.css";

export const metadata: Metadata = {
  title: "Luogu Father",
  description: "算法训练与实时教学平台",
};

const THEME_INIT_SCRIPT = `(function(){try{var p=localStorage.getItem("lf-theme-preference");var t=p==="dark"?"dark":p==="system"&&window.matchMedia&&window.matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";document.documentElement.setAttribute("data-theme",t);}catch(e){document.documentElement.setAttribute("data-theme","light");}})();`;

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="zh-CN" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body>
        <ThemeProvider>{children}</ThemeProvider>
      </body>
    </html>
  );
}
