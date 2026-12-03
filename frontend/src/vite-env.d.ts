/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** The build stamp: VERSION's contents, the short commit and its date (YYYY-MM-DD). */
  readonly VITE_INSIGHT_VERSION?: string;
  readonly VITE_INSIGHT_COMMIT?: string;
  readonly VITE_INSIGHT_COMMIT_DATE?: string;
  /** Showcase (0284): when set at build time, outbound links go through the Worker's /go click counter. */
  readonly VITE_SHOWCASE_GO?: string;
}
