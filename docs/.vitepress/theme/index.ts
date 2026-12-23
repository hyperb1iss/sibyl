import type { Theme } from "vitepress";
import DefaultTheme from "vitepress/theme";
import { h } from "vue";
import Hive from "./Hive.vue";
import "./hex.css";

declare global {
  interface Window {
    renderMermaidNow?: () => Promise<void>;
  }
}

export default {
  extends: DefaultTheme,
  Layout: () => h(DefaultTheme.Layout, null, { "home-hero-image": () => h(Hive) }),
  setup() {
    // VitePress emits ```mermaid fences as static code blocks; we convert
    // them to live SVG diagrams and re-theme them when the color mode flips.
    if (typeof window === "undefined") return;

    const isDarkMode = () =>
      document.documentElement.classList.contains("dark") ||
      document.documentElement.getAttribute("data-theme") === "dark";

    // Mermaid writes these into the SVG, so it needs values, not variables.
    const themeVariables = () => {
      const dark = isDarkMode();
      const page = dark ? "#130c26" : "#ffffff";
      const text = dark ? "#f4f0ff" : "#120a24";
      const group = dark ? "#1d1338" : "#e6dcfb";
      return {
        darkMode: dark,
        background: page,
        primaryColor: "#9d78ff",
        mainBkg: "#9d78ff",
        primaryBorderColor: "#9d78ff",
        nodeBorder: "#9d78ff",
        primaryTextColor: "#07050d",
        nodeTextColor: "#07050d",
        textColor: text,
        lineColor: text,
        secondaryColor: "#80ffea",
        tertiaryColor: group,
        clusterBkg: group,
        clusterBorder: group,
        titleColor: text,
        edgeLabelBackground: page,
        actorBkg: "#9d78ff",
        actorBorder: "#9d78ff",
        actorTextColor: "#07050d",
        actorLineColor: text,
        signalColor: text,
        signalTextColor: text,
        labelBoxBkgColor: "#80ffea",
        labelBoxBorderColor: "#80ffea",
        labelTextColor: "#07050d",
        loopTextColor: text,
        noteBkgColor: "#f1fa8c",
        noteBorderColor: "#f1fa8c",
        noteTextColor: "#07050d",
        fontSize: "16px",
        fontFamily: "Saira, system-ui, sans-serif",
      };
    };

    const getMermaidConfig = () => ({
      startOnLoad: false,
      theme: "base" as const,
      themeVariables: themeVariables(),
      securityLevel: "loose" as const,
      flowchart: {
        htmlLabels: true,
        curve: "linear",
      },
    });

    let mermaidLoadPromise: Promise<any> | null = null;
    const ensureMermaid = async () => {
      if (!mermaidLoadPromise) {
        // A plain dynamic import lets Vite bundle mermaid as a lazy
        // chunk. A bare deep path behind @vite-ignore reached the
        // browser unresolved, so no diagram ever rendered.
        mermaidLoadPromise = import("mermaid").then((mod) => mod.default ?? mod);
      }
      return mermaidLoadPromise;
    };

    const convertCodeFences = () => {
      let converted = 0;
      const wrappers = Array.from(
        document.querySelectorAll<HTMLDivElement>("div.language-mermaid"),
      );
      for (const wrap of wrappers) {
        const code = wrap.querySelector("code");
        const text = (code?.textContent ?? wrap.textContent ?? "").trim();
        if (!text) continue;
        const container = document.createElement("div");
        container.className = "mermaid-diagram";
        container.dataset.mermaidSource = text;
        container.textContent = text;
        wrap.replaceWith(container);
        converted++;
      }

      const pres = Array.from(document.querySelectorAll<HTMLPreElement>("pre"));
      for (const pre of pres) {
        const code = pre.querySelector("code");
        const isMermaid =
          pre.className.includes("language-mermaid") ||
          code?.className.includes("language-mermaid");
        if (!isMermaid) continue;
        const text = (code?.textContent ?? pre.textContent ?? "").trim();
        if (!text) continue;
        const container = document.createElement("div");
        container.className = "mermaid-diagram";
        container.dataset.mermaidSource = text;
        container.textContent = text;
        pre.replaceWith(container);
        converted++;
      }

      return converted;
    };

    const resetExistingDiagrams = () => {
      let reset = 0;
      document.querySelectorAll<HTMLElement>(".mermaid-diagram").forEach((diagram) => {
        const source = diagram.dataset.mermaidSource;
        if (!source) return;
        diagram.textContent = source;
        reset++;
      });
      return reset;
    };

    const addZoomListeners = () => {
      setTimeout(() => {
        document.querySelectorAll(".mermaid-diagram").forEach((diagram) => {
          const svg = diagram.querySelector("svg");
          if (!svg || svg.dataset.zoomEnabled) return;

          svg.dataset.zoomEnabled = "true";
          svg.style.cursor = "zoom-in";

          svg.addEventListener("click", () => {
            const modal = document.createElement("div");
            modal.className = "mermaid-zoom-modal";
            modal.appendChild(svg.cloneNode(true));
            modal.addEventListener("click", () => modal.remove());

            const handleEscape = (e: KeyboardEvent) => {
              if (e.key === "Escape") {
                modal.remove();
                document.removeEventListener("keydown", handleEscape);
              }
            };
            document.addEventListener("keydown", handleEscape);
            document.body.appendChild(modal);
          });
        });
      }, 100);
    };

    const renderMermaid = async (force = false) => {
      const newlyConverted = convertCodeFences();
      const resetCount = force ? resetExistingDiagrams() : 0;
      if (newlyConverted === 0 && resetCount === 0) return;
      try {
        const mermaid = await ensureMermaid();
        mermaid.initialize(getMermaidConfig());
        await mermaid.run({ querySelector: ".mermaid-diagram" });
        addZoomListeners();
      } catch (err) {
        console.warn("Mermaid failed to render:", err);
      }
    };

    // Debug helper: call window.renderMermaidNow() from devtools.
    window.renderMermaidNow = () => renderMermaid(true);

    // Re-theme diagrams when the color mode changes, debounced so a rapid
    // toggle does not trigger overlapping mermaid.run() passes.
    const scheduleThemeRender = (() => {
      let timer: number | null = null;
      return () => {
        if (timer) window.clearTimeout(timer);
        timer = window.setTimeout(() => {
          timer = null;
          renderMermaid(true);
        }, 120);
      };
    })();

    const themeObserver = new MutationObserver((mutations) => {
      for (const mutation of mutations) {
        if (mutation.type === "attributes") {
          scheduleThemeRender();
          break;
        }
      }
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class", "data-theme"],
    });

    const mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
    if (typeof mediaQuery.addEventListener === "function") {
      mediaQuery.addEventListener("change", scheduleThemeRender);
    }

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => {
        setTimeout(renderMermaid, 100);
      });
    } else {
      setTimeout(renderMermaid, 100);
    }

    // VitePress SPA navigation swaps page content without a reload.
    window.addEventListener("vitepress:after-route-changed", () => {
      setTimeout(renderMermaid, 100);
    });
  },
} satisfies Theme;
