import { createContext, runInContext } from "node:vm";
import { describe, expect, it, vi } from "vitest";
import { MAP_MARKER_RUNTIME, MAP_SELECTION_SCRIPT } from "./mapMarkerRuntime";

type Feature = { id: string | number; properties: Record<string, unknown>; options: { iconImageHref?: string } };
const lot = (id: number, lat = 57.65, lon = 39.87) => ({
  type: "Feature", id, geometry: { type: "Point", coordinates: [lat, lon] },
  properties: { kind: "lot", title: `Помещение ${id}, пр-кт Октября, 46`, review_status: null },
});

function engine() {
  const objects = new Map<string | number, Feature>();
  const manager = {
    add: vi.fn((payload: { features: Feature[] }) => payload.features.forEach(f => objects.set(f.id, f))),
    remove: vi.fn((ids: Array<string | number>) => ids.forEach(id => objects.delete(id))),
    removeAll: vi.fn(() => objects.clear()),
    objects: { getById: (id: string | number) => objects.get(id), setObjectOptions: vi.fn((id: string | number, options: Feature['options']) => { const object = objects.get(id); if (object) object.options = options; }) },
  };
  const frames: Array<() => void> = [];
  const send = vi.fn();
  const camera = { getZoom: () => 18, setCenter: vi.fn() };
  const context = createContext({
    suppliedManager: manager, send, performance: { now: () => 0 },
    requestAnimationFrame: (fn: () => void) => { frames.push(fn); return frames.length; },
    map: camera,
  });
  runInContext(`
    let lots=[],selectedId=null,mode='direct',directEnabled=true,directDataset={version:'v1'},directGeneration=1,directFilterKey='',directWanted=new Set();
    let tileManager=suppliedManager,legacyManager=suppliedManager,manager=suppliedManager;
    const tileObjects=new Map(),tileLots=new Map();
    function activateManager(next){manager=next;}
    function esc(value){return String(value??'');}
    ${MAP_MARKER_RUNTIME}
    ${MAP_SELECTION_SCRIPT}
    globalThis.engine={installDirectPayload,updateTileReview,applyReviewStatuses,commitReviewStatuses,updateSelection,clearTileMarkers,removeTile,selectMapObject,clusterSelection,applyPublicationGroups,
      getReview:id=>tileLots.get(id)?.review_status,legacy:items=>{lots=items;mode='legacy';renderLots();}};
  `, context);
  const api = context.engine as {
    installDirectPayload: (key: string, value: unknown) => void;
    updateTileReview: (id: number, status: string) => void;
    applyReviewStatuses: (values: Array<{ id: number; review_status: string | null; inactive?: boolean }>) => void;
    commitReviewStatuses: (values: Array<{ id: number; review_status: string }>) => void;
    updateSelection: (id: number | null, focus?: boolean) => void;
    clearTileMarkers: () => void;
    removeTile: (key: string) => void;
    selectMapObject: (id: string | number) => void;
    applyPublicationGroups: (groups: Array<{primaryId: number; lotIds: number[]}>) => void;
    getReview: (id: number) => string | null;
    legacy: (values: unknown[]) => void;
  };
  return {
    ...api, objects, manager, send, camera,
    install: (key: string, features: unknown[]) => api.installDirectPayload(key, { type: "FeatureCollection", features }),
    flush: () => { while (frames.length) frames.shift()!(); },
    image: (id: string | number) => decodeURIComponent(objects.get(id)?.options.iconImageHref || ""),
  };
}

describe("map marker state and coincident publications", () => {
  it("removes a closed publication without hiding an active neighbor or losing its saved review", () => {
    const e = engine();
    e.install("a", [lot(1), lot(2)]); e.flush();
    e.commitReviewStatuses([{ id: 1, review_status: "approved" }]);
    e.applyReviewStatuses([{ id: 1, review_status: null, inactive: true }]); e.flush();
    expect([...e.objects.keys()]).toEqual([2]);
    e.removeTile("a"); e.install("a", [lot(1)]); e.flush();
    expect(e.objects.size).toBe(0);
    e.applyReviewStatuses([{ id: 1, review_status: null }]); e.flush();
    expect(e.image(1)).toContain("#169b72");
  });
  it("centers a selected direct marker using tile coordinates without a legacy list", () => {
    const e = engine(); e.install("a", [lot(1)]); e.flush();
    e.updateSelection(1, true); e.flush();
    expect(e.camera.setCenter).toHaveBeenCalledWith([57.65, 39.87], 18);
  });
  it("keeps two saved red reviews after selecting other lots, late hydration and a cached tile reload", () => {
    const e = engine();
    const stale = [lot(1), lot(2, 57.66), lot(3, 57.67)];
    e.install("tile", stale); e.flush();
    e.updateTileReview(1, "rejected"); e.updateSelection(2); e.flush();
    e.updateTileReview(2, "rejected"); e.updateSelection(3); e.flush();
    e.applyReviewStatuses([{ id: 1, review_status: null }, { id: 2, review_status: null }]); e.flush();
    expect(e.image(1)).toContain('#dc5261');
    expect(e.image(2)).toContain('#dc5261');
    expect(e.getReview(1)).toBe("rejected");
    e.clearTileMarkers(); e.install("cached", stale); e.flush();
    expect(e.image(1)).toContain('#dc5261');
    expect(e.image(2)).toContain('#dc5261');
  });

  it("restores every saved review before tiles arrive, including after iframe restart", () => {
    const e = engine();
    e.commitReviewStatuses([{ id: 1, review_status: "approved" }, { id: 2, review_status: "maybe" }]);
    e.install("tile", [lot(1), lot(2, 57.66)]); e.flush();
    expect(e.image(1)).toContain('#169b72');
    expect(e.image(2)).toContain('#d99712');
  });

  it("preserves building-only precision through direct single/coincident markers and click previews", () => {
    const e = engine();
    const house = lot(11);
    const building = { ...house, properties: { ...house.properties, geo_precision: "building" } };
    e.install("a", [building]); e.flush();
    expect(e.objects.get(11)?.properties.geo_precision).toBe("building");
    expect(e.objects.get(11)?.properties.hintContent).toContain("Дом подтверждён");
    e.selectMapObject(11);
    expect(e.send).toHaveBeenLastCalledWith("bankrotai-select", expect.objectContaining({
      lotId: 11, preview: expect.objectContaining({ geo_precision: "building" }),
    }));
    e.install("b", [lot(12)]); e.flush();
    const group = [...e.objects.values()][0];
    expect(group.properties.count).toBe(2);
    const members = group.properties.members as Array<{id: number; geo_precision?: string}>;
    expect(members.find(member => member.id === 11)?.geo_precision).toBe("building");
    expect(members.find(member => member.id === 12)?.geo_precision).toBeUndefined();
    e.selectMapObject(group.id);
    expect(e.send).toHaveBeenLastCalledWith("bankrotai-cluster-select", expect.objectContaining({
      lots: expect.arrayContaining([expect.objectContaining({ id: 11, geo_precision: "building" })]),
    }));
    e.legacy([{ id: 11, lat: 57.65, lon: 39.87, geo_precision: "building" }]); e.flush();
    expect(e.objects.get(11)?.properties.geo_precision).toBe("building");
    e.selectMapObject(11);
    expect(e.send).toHaveBeenLastCalledWith("bankrotai-select", expect.objectContaining({
      preview: expect.objectContaining({ geo_precision: "building" }),
    }));
  });

  it("groups exactly coincident lots across tiles, deduplicates IDs and opens all member previews", () => {
    const e = engine();
    e.install("a", [lot(2), lot(1)]); e.install("b", [lot(2), lot(3)]); e.flush();
    expect(e.objects.size).toBe(1);
    const group = [...e.objects.values()][0];
    expect(group.properties.count).toBe(3);
    expect(e.image(group.id)).toContain('>3</text>');
    e.selectMapObject(group.id);
    expect(e.send).toHaveBeenCalledWith("bankrotai-cluster-select", expect.objectContaining({
      lotIds: [1, 2, 3], lots: expect.arrayContaining([expect.objectContaining({ id: 1, title: expect.stringContaining("Октября") })]),
    }));
    e.removeTile("b"); e.flush();
    expect([...e.objects.values()][0].properties.count).toBe(2);
  });

  it("counts distinct sales rather than source copies and preserves every publication", () => {
    const e = engine(); e.install("a", [lot(1), lot(2), lot(3)]); e.flush();
    e.updateTileReview(2, "rejected");
    e.applyPublicationGroups([{primaryId: 2, lotIds: [1, 2]}]); e.flush();
    const group = [...e.objects.values()][0];
    expect(group.properties.count).toBe(2);
    e.selectMapObject(group.id);
    expect(e.send).toHaveBeenLastCalledWith("bankrotai-cluster-select", expect.objectContaining({lotIds: [2, 3], lots: expect.arrayContaining([expect.objectContaining({id: 2, publication_ids: [1, 2]})])}));
    e.removeTile("a"); e.install("b", [lot(1), lot(2)]); e.flush();
    expect([...e.objects.keys()]).toEqual([2]);
    expect(e.image(2)).not.toContain('</text>');
    expect(e.image(2)).toContain('#dc5261');
    e.selectMapObject(2);
    expect(e.send).toHaveBeenLastCalledWith("bankrotai-select", expect.objectContaining({lotId: 2, preview: expect.objectContaining({publication_ids: [1, 2]})}));
  });

  it("does not group nearby separate buildings or merge publications in the data", () => {
    const e = engine(); e.install("a", [lot(1), lot(2, 57.6501)]); e.flush();
    expect([...e.objects.keys()]).toEqual([1, 2]);
    e.selectMapObject(2);
    expect(e.send).toHaveBeenCalledWith("bankrotai-select", expect.objectContaining({ lotId: 2 }));
  });

  it("coalesces multiple arriving tiles into one render and leaves unrelated markers untouched on review", () => {
    const e = engine();
    e.install("a", [lot(1)]); e.install("b", [lot(2, 57.66)]); e.install("c", [lot(3, 57.67)]);
    expect(e.manager.add).not.toHaveBeenCalled(); e.flush();
    expect(e.manager.add).toHaveBeenCalledTimes(1);
    e.manager.add.mockClear();
    e.updateTileReview(1, "rejected"); e.flush();
    expect(e.manager.add).not.toHaveBeenCalled();
    expect(e.manager.objects.setObjectOptions).toHaveBeenCalledWith(1, expect.objectContaining({ iconImageHref: expect.stringContaining('%23dc5261') }));
  });

  it("preserves saved colors when the legacy viewport is replaced by stale data", () => {
    const e = engine();
    e.updateTileReview(1, "rejected");
    e.legacy([{ id: 1, lat: 57.65, lon: 39.87, review_status: null }]); e.flush();
    expect(e.image(1)).toContain('#dc5261');
  });

  it("does not rebuild unrelated legacy markers when a review changes", () => {
    const e = engine();
    e.legacy([{ id: 1, lat: 57.65, lon: 39.87 }, { id: 2, lat: 57.66, lon: 39.87 }]); e.flush();
    e.manager.add.mockClear();
    e.updateTileReview(1, "rejected"); e.flush();
    expect(e.manager.removeAll).not.toHaveBeenCalled();
    expect(e.manager.add).not.toHaveBeenCalled();
    expect(e.manager.objects.setObjectOptions).toHaveBeenCalledWith(1, expect.objectContaining({ iconImageHref: expect.stringContaining('%23dc5261') }));
  });

  it("retains the archived marker appearance even when the lot has a positive review", () => {
    const e = engine();
    e.install("a", [{ ...lot(1), options: { preset: "islands#blackDotIcon" } }]);
    e.updateTileReview(1, "approved"); e.flush();
    expect(e.image(1)).toContain('#334155');
  });
});
