// Runs inside the isolated Yandex iframe. Keep its state independent of tile
// lifetimes: a public snapshot must never replace a saved personal review.
export const MAP_MARKER_RUNTIME = String.raw`
const savedReviews = new Map(), markerImages = new Map(), tilePayloads = new Map(), renderedMarkers = new Map(), legacyRenderedMarkers = new Map();
const publicationGroups = new Map(), inspectedPoints = new Set();
const inactiveLotIds = new Set();
let markerFrame = null, lastDirectSignature = '';
function ended(l) { return l.is_archived || ['closed', 'completed', 'cancelled', 'canceled', 'failed', 'annulled', 'archive', 'archived'].includes(String(l.status || '').toLowerCase()); }
function reviewed(l) { const status = savedReviews.get(Number(l.id)); return status === undefined ? l : { ...l, review_status: status }; }
function color(raw) { const l = reviewed(raw); if (ended(l))
    return '#334155'; return l.review_status === 'approved' ? '#169b72' : l.review_status === 'maybe' ? '#d99712' : l.review_status === 'rejected' ? '#dc5261' : '#8493a8'; }
function icon(l, count = 0) { const members = l.members || [], colors = new Set(members.map(color)), c = members.length ? (colors.size === 1 ? [...colors][0] : '#3168d8') : color(l), selected = members.length ? members.some(v => Number(v.id) === selectedId) : (Number(l.id) === selectedId || l.publication_ids?.includes(selectedId)), key = c + ':' + selected + ':' + count; if (markerImages.has(key))
    return markerImages.get(key); const content = count ? '<text x="24" y="29" text-anchor="middle" fill="white" font-family="Arial,sans-serif" font-size="' + (String(count).length > 3 ? 14 : 20) + '" font-weight="700">' + count + '</text>' : '<path d="M15 31V19l9-5 9 5v12M12 32h24M21 32v-8h6v8M18 20h1m10 0h1" fill="none" stroke="white" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/>'; const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="44" height="56" viewBox="0 0 48 60"><ellipse cx="24" cy="56" rx="8" ry="2" fill="#0f172a" opacity=".14"/>' + (selected ? '<path d="M24 2C12 2 3 11 3 23c0 14 21 32 21 32s21-18 21-32C45 11 36 2 24 2Z" fill="none" stroke="#2563eb" stroke-width="3"/>' : '') + '<path d="M24 4C13 4 5 12 5 23c0 13 19 29 19 29s19-16 19-29C43 12 35 4 24 4Z" fill="' + c + '" stroke="white" stroke-width="2.5"/><path d="M12 20c1-8 9-12 17-9" fill="none" stroke="white" stroke-opacity=".22" stroke-width="2" stroke-linecap="round"/>' + content + '</svg>'; const uri = 'data:image/svg+xml;charset=UTF-8,' + encodeURIComponent(svg); markerImages.set(key, uri); if (markerImages.size > 256)
    markerImages.delete(markerImages.keys().next().value); return uri; }
function opts(l, count = 0) { return { iconLayout: 'default#image', iconImageHref: icon(l, count), iconImageSize: [44, 56], iconImageOffset: [-22, -48], zIndex: Number(l.id) === selectedId ? 1000 : undefined }; }
function directPreset(status, currentStatus) { return ended({ status: currentStatus }) ? 'islands#blackDotIcon' : status === 'approved' ? 'islands#greenDotIcon' : status === 'maybe' ? 'islands#yellowDotIcon' : status === 'rejected' ? 'islands#redDotIcon' : 'islands#grayDotIcon'; }
function feature(raw) { const l = reviewed(raw), cluster = l.kind === 'cluster'; return { type: 'Feature', id: cluster ? String(l.id) : Number(l.id), geometry: { type: 'Point', coordinates: [l.lat, l.lon] }, properties: { hintContent: cluster ? esc(l.count + ' лотов') : esc(l.geo_precision === 'building' ? 'Дом подтверждён; квартира/помещение не идентифицировано' : l.title || 'Лот №' + l.id), iconContent: cluster ? String(l.count) : undefined, lotId: cluster ? undefined : Number(l.id), ...(l.geo_precision === 'building' ? { geo_precision: 'building' } : {}), kind: l.kind || 'lot', bounds: l.bounds, review_status: l.review_status, is_archived: l.is_archived, status: l.status, title: l.title, publication_ids: l.publication_ids, current_price: l.current_price, start_price: l.start_price }, options: cluster ? { preset: 'islands#blueCircleIcon' } : opts(l) }; }
function directPreview(raw) { const p = raw?.properties || {}, coords = raw?.geometry?.coordinates; if (p.kind !== 'lot' || !Array.isArray(coords) || coords.length !== 2)
    return null; return reviewed({ kind: 'lot', ...(p.geo_precision === 'building' ? { geo_precision: 'building' } : {}), publication_ids: p.publication_ids, id: Number(raw.id), lat: Number(coords[0]), lon: Number(coords[1]), title: p.title || 'Лот №' + raw.id, address: p.address || null, current_price: p.current_price, start_price: p.start_price, status: p.status, is_archived: p.is_archived || raw.options?.preset === 'islands#blackDotIcon', review_status: p.review_status }); }
function groupedFeatures(features) { const ordinary = [], points = new Map(), seen = new Set(); for (const raw of features) {
    const lot = directPreview(raw);
    if (!lot) {
        ordinary.push(raw);
        continue;
    }
    if (inactiveLotIds.has(Number(lot.id)) || seen.has(lot.id))
        continue;
    seen.add(lot.id);
    const key = lot.lat.toFixed(6) + ',' + lot.lon.toFixed(6);
    if (!points.has(key))
        points.set(key, []);
    points.get(key).push(lot);
} for (const [key, rawMembers] of points) {
    const signature = rawMembers.map(l => l.id).sort((a,b) => a-b).join(',');
    if (rawMembers.length > 1 && !inspectedPoints.has(signature)) {
        inspectedPoints.add(signature);
        if (inspectedPoints.size > 512) inspectedPoints.delete(inspectedPoints.values().next().value);
        send('bankrotai-publication-candidates', {lots: rawMembers});
    }
    const members = [], consumed = new Set();
    for (const lot of rawMembers) {
        if (consumed.has(lot.id)) continue;
        const group = publicationGroups.get(lot.id);
        const copies = group ? rawMembers.filter(l => group.lotIds.includes(l.id)) : [lot];
        copies.forEach(l => consumed.add(l.id));
        const primary = copies.find(l => l.id === group?.primaryId) || lot;
        members.push({...primary, publication_ids: copies.map(l => l.id),
            review_status: primary.review_status || copies.find(l => l.review_status)?.review_status || null});
    }
    members.sort((a, b) => a.id - b.id);
    if (members.length === 1) {
        ordinary.push(feature(members[0]));
        continue;
    }
    const l = { ...members[0], id: 'point:' + key, members };
    ordinary.push({ type: 'Feature', id: l.id, geometry: { type: 'Point', coordinates: [l.lat, l.lon] }, properties: { kind: 'coincident', count: members.length, members, hintContent: members.length + ' лотов в этой точке' }, options: opts(l, members.length) });
} return ordinary; }
function applyPublicationGroups(groups) {
    for (const group of groups || []) {
        for (const id of group.lotIds || []) publicationGroups.set(Number(id), group);
    }
    if (mode === 'legacy') renderLots(); else scheduleMarkers();
}
function openCoincident(members, clusterId) { const unique = [...new Map(members.map(reviewed).map(l => [Number(l.id), l])).values()]; send('bankrotai-publication-candidates', {lots: unique}); send('bankrotai-cluster-select', { clusterId, lotIds: unique.map(l => l.id), lots: unique, zoom: map.getZoom() }); }
function clusterSelection(clusterId, objects) { const entries = Array.isArray(objects) ? objects : [], members = entries.flatMap(o => o.properties?.members || [directPreview(o)]).filter(Boolean); if (members.length < 2)
    return false; const samePoint = members.every(l => Math.abs(l.lat - members[0].lat) < 1e-6 && Math.abs(l.lon - members[0].lon) < 1e-6); if (samePoint || map.getZoom() >= 18) {
    openCoincident(members, clusterId);
    return true;
} return false; }
function selectMapObject(id) { const object = manager.objects.getById(id); if (object?.properties?.kind === 'coincident') {
    openCoincident(object.properties.members, id);
    return;
} if (object?.properties?.kind === 'cluster' && Array.isArray(object.properties.bounds)) {
    const b = object.properties.bounds;
    map.setBounds([[b[1], b[0]], [b[3], b[2]]], { checkZoomRange: true, zoomMargin: 24 });
    return;
} send('bankrotai-select', { lotId: Number(id), preview: directPreview(object) }); }
function applyMarkerDiff(target, features, previous) {
    const wanted = new Map(features.map(f => [f.id, f])), remove = [], add = [];
    for (const [id, old] of previous) {
        const next = wanted.get(id);
        if (next && JSON.stringify(next) !== old) {
            const current = target.objects.getById(id);
            if (current && JSON.stringify(current.geometry) === JSON.stringify(next.geometry) && current.properties.kind === next.properties.kind) {
                current.properties = next.properties;
                // Rebuild the live overlay; removing/readding the same ID can reuse an old Yandex image.
                target.objects.setObjectOptions(id, next.options);
                previous.set(id, JSON.stringify(next));
                continue;
            }
        }
        if (!next || JSON.stringify(next) !== old) { remove.push(id); previous.delete(id); }
    }
    for (const [id, f] of wanted) if (!previous.has(id)) { add.push(f); previous.set(id, JSON.stringify(f)); }
    if (remove.length) target.remove(remove);
    if (add.length) target.add({type: 'FeatureCollection', features: add});
}
function flushMarkers() {
    markerFrame = null;
    if (!tileManager || !['tiles', 'direct'].includes(mode)) return;
    // Avoid a blank map while replacing the previous immutable viewport.
    if (![...tilePayloads.values()].some(items => items.length) && renderedMarkers.size && mode === 'direct' && [...directWanted].some(key => !tileObjects.has(key))) return;
    const started = performance.now(), features = groupedFeatures([...tilePayloads.values()].flat());
    applyMarkerDiff(tileManager, features, renderedMarkers);
    send('bankrotai-rendered', {durationMs: performance.now() - started, count: features.reduce((n, f) => n + (f.properties.kind === 'coincident' ? f.properties.count : 1), 0)});
}
function scheduleMarkers() { if (markerFrame === null)
    markerFrame = requestAnimationFrame(flushMarkers); }
function renderLots() {
    if (!map || !legacyManager) return;
    const started = performance.now();
    activateManager(legacyManager);
    const features = groupedFeatures(lots.filter(l => Number.isFinite(l.lat) && Number.isFinite(l.lon)).map(feature));
    applyMarkerDiff(legacyManager, features, legacyRenderedMarkers);
    requestAnimationFrame(() => send('bankrotai-rendered', {durationMs: performance.now() - started, count: lots.length}));
}
function clearTileMarkers() { tileManager?.removeAll(); tileObjects.clear(); tileLots.clear(); tilePayloads.clear(); renderedMarkers.clear(); }
function removeTile(key) { tileObjects.delete(key); tilePayloads.delete(key); rebuildTileLots(); scheduleMarkers(); }
function rebuildTileLots() { tileLots.clear(); for (const payload of tilePayloads.values())
    for (const f of payload) {
        const p = directPreview(f);
        if (p)
            tileLots.set(p.id, p);
    } }
function syncTiles(entries) { if (!map || !tileManager)
    return; if (!entries.length) {
    if (mode === 'tiles') {
        clearTileMarkers();
        mode = 'legacy';
        renderLots();
    }
    return;
} if (mode !== 'tiles') {
    activateManager(tileManager);
    clearTileMarkers();
    mode = 'tiles';
} const wanted = new Set(entries.map(e => e.key)); for (const key of tileObjects.keys())
    if (!wanted.has(key)) {
        tileObjects.delete(key);
        tilePayloads.delete(key);
    } for (const e of entries) {
    tilePayloads.set(e.key, (e.features || []).map(feature));
    tileObjects.set(e.key, (e.features || []).map(f => f.id));
} rebuildTileLots(); scheduleMarkers(); }
function installDirectPayload(key, payload, generation = directGeneration) { if (!directEnabled || generation !== directGeneration || !payload || payload.type !== 'FeatureCollection' || !Array.isArray(payload.features) || tileObjects.has(key))
    return; activateManager(tileManager); mode = 'direct'; tilePayloads.set(key, payload.features); tileObjects.set(key, payload.features.map(f => f.id)); for (const f of payload.features) {
    const lot = directPreview(f);
    if (lot)
        tileLots.set(lot.id, lot);
} scheduleMarkers(); }
function requestDirectTiles() { if (!directEnabled || !directDataset || !map)
    return; const visible = directVisibleTiles(), version = directDataset.version, signature = version + '|' + directFilterKey + '|' + visible.map(t => t.key).sort().join(';'); if (signature === lastDirectSignature)
    return; lastDirectSignature = signature; const generation = ++directGeneration; directWanted = new Set(visible.map(t => version + '/' + t.key)); let removed = false; for (const key of [...tileObjects.keys()])
    if (!directWanted.has(key)) {
        tileObjects.delete(key);
        tilePayloads.delete(key);
        removed = true;
    } if (removed) {
    rebuildTileLots();
    scheduleMarkers();
} const missing = visible.filter(t => !tileObjects.has(version + '/' + t.key)); send('bankrotai-request-tiles', { version, filterKey: directFilterKey, generation, visible: missing.map(({ z, x, y }) => ({ z, x, y })), prefetch: directNeighborTiles(visible).map(({ z, x, y }) => ({ z, x, y })) }); if (!missing.length)
    scheduleMarkers(); }
function setDirectDataset(enabled, dataset, filterKey = '') { const nextEnabled = Boolean(enabled && dataset?.version), same = nextEnabled === directEnabled && dataset?.version === directDataset?.version && String(filterKey || '') === directFilterKey; directEnabled = nextEnabled; directDataset = directEnabled ? dataset : null; directFilterKey = String(filterKey || ''); if (same)
    return; lastDirectSignature = ''; directGeneration++; directWanted = new Set(); clearTileMarkers(); if (!directEnabled) {
    if (mode === 'direct') {
        mode = 'legacy';
        renderLots();
    }
    return;
} activateManager(tileManager); mode = 'direct'; const bootstrap = !directFilterKey && Array.isArray(dataset.bootstrap_tiles) ? dataset.bootstrap_tiles : []; for (const entry of bootstrap)
    if (entry?.payload)
        installDirectPayload(dataset.version + '/' + entry.z + '/' + entry.x + '/' + entry.y, entry.payload, directGeneration); requestDirectTiles(); }
function updateTileReview(lotId, status) { const id = Number(lotId); savedReviews.set(id, status); const lot = tileLots.get(id); if (lot)
    tileLots.set(id, { ...lot, review_status: status }); const legacy = lots.find(l => Number(l.id) === id); if (legacy)
    legacy.review_status = status; if (mode === 'direct' || mode === 'tiles')
    scheduleMarkers();
else
    renderLots(); return Boolean(lot || legacy); }
function commitReviewStatuses(items) { if (!Array.isArray(items))
    return; for (const item of items) {
    const id = Number(item.id);
    savedReviews.set(id, item.review_status);
    const lot = tileLots.get(id);
    if (lot)
        tileLots.set(id, { ...lot, review_status: item.review_status });
    const legacy = lots.find(l => Number(l.id) === id);
    if (legacy)
        legacy.review_status = item.review_status;
} if (mode === 'direct' || mode === 'tiles')
    scheduleMarkers();
else
    renderLots(); }
function applyReviewStatuses(items) { if (!Array.isArray(items))
    return; for (const item of items) {
    const id = Number(item?.id);
    if (item.inactive === true) inactiveLotIds.add(id);
    else inactiveLotIds.delete(id);
    if (savedReviews.has(id))
        continue;
    const lot = tileLots.get(id);
    if (lot)
        tileLots.set(id, { ...lot, review_status: item.review_status ?? null });
    for (const payload of tilePayloads.values())
        for (const f of payload)
            if (Number(f.id) === id && f.properties?.kind === 'lot')
                f.properties = { ...f.properties, review_status: item.review_status ?? null };
} if (mode === 'legacy') renderLots(); else scheduleMarkers(); }
`;

export const MAP_SELECTION_SCRIPT = String.raw`
function updateSelection(nextId, focus = false) { selectedId = nextId == null ? null : Number(nextId); if (mode === 'direct' || mode === 'tiles')
    scheduleMarkers();
else
    renderLots(); const selected = (mode === 'direct' || mode === 'tiles') ? tileLots.get(Number(selectedId)) : lots.find(l => Number(l.id) === selectedId); if (focus && selected && Number.isFinite(selected.lat) && Number.isFinite(selected.lon))
    map.setCenter([selected.lat, selected.lon], Math.max(map.getZoom(), 16)); }
`;
