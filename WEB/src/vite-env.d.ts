/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_YANDEX_MAPS_API_KEY?: string;
  readonly VITE_YANDEX_ISOLATED_FRAME_ENABLED?: string;
  readonly VITE_YANDEX_MAP_FRAME_ORIGIN?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
