// Public storage failures must not leave the map waiting indefinitely before
// the authenticated, same-version tile endpoint can be used.
export const PUBLIC_MAP_TILE_WAIT_MS = 2500;

export function withTileDeadline<T>(load: Promise<T>, waitMs = PUBLIC_MAP_TILE_WAIT_MS): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Публичный тайл не ответил вовремя")), waitMs);
    load.then(
      value => { clearTimeout(timer); resolve(value); },
      error => { clearTimeout(timer); reject(error); },
    );
  });
}
