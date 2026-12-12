/** Compact projection of the approved BioXP physical deck; never a motion model.
 * Native addressing: retained machine-206 rows/resources and OEM button enum bindings.
 * Artwork: approved physical-model polygons (illustration estimates, not dimensions).
 * Projection and orientation match BioXP-Physical-Deck.html unchanged.
 * Source SHA256: 56e4a369df566b6adf9e8afb028fa9cf404695a8912b790172c1893487094aee
 */
export type BioXpDeckSelection = { station: string; wells: string[] };
export type BioXpDeckStation = { id: string; label: string; locationId: number | null; tipTray: number | null; wells: string[] };
export type DeckWell = { well: string; row: number; column: number; x: number; y: number };
export type DeckBounds = { x: number; y: number; width: number; height: number };
export type DeckResource = BioXpDeckStation & { points: DeckWell[]; bounds: DeckBounds; kind: 'strip' | 'rack' | 'plate' };
const stepsPerMm = 236.94;
const xMax = 119541.50999505838;
export const projectDeckPoint = (x: number, y: number): [number, number] => [60 + 2 * (xMax - x) / stepsPerMm, 70 + 2 * y / stepsPerMm];
export const deckSize = { width: 1129.0445682034133, height: 1093.7292141470416 };
const seeds: [string, string, number | null, number | null, number, number, number][] = [["LOC_MS","Magnetic station",0,null,26213,9241,12],["LOC_OC","Output chiller",1,null,26213,42413,12],["LOC_TC","Thermal cycler",2,null,67606,9241,12],["LOC_RC","Reagent chiller",3,null,67677,45256,12],["TECANRACK1","Tip rack 1",7,1,60571,71755,12],["TECANRACK2","Tip rack 2",8,2,25029,71755,12],["TECANRACK3","Tip rack 3",9,3,60571,95449,12],["TECANRACK4","Tip rack 4",10,4,25029,95449,12],["LOC_STRIP1","Strip 1",11,null,75022,83403,1],["LOC_STRIP2","Strip 2",12,null,72890,83403,1],["LOC_STRIP3","Strip 3",13,null,70758,83403,1],["LOC_STRIP4","Strip 4",14,null,68625,83403,1]];
export function deckBounds(points: { x: number; y: number }[]): DeckBounds {
    const xs = points.map(p => p.x), ys = points.map(p => p.y);
    const x = Math.min(...xs), y = Math.min(...ys);
    return { x, y, width: Math.max(...xs) - x, height: Math.max(...ys) - y };
}
export const deckResources: DeckResource[] = seeds.map(([id, label, locationId, tipTray, x, y, columns]) => {
    const points = Array.from({ length: 8 * columns }, (_, i) => {
        const row = Math.floor(i / columns), column = i % columns;
        const [px, py] = projectDeckPoint(x - 2132 * column, y + 2132 * row);
        return { well: `${String.fromCharCode(65 + row)}${column + 1}`, row, column, x: px, y: py };
    });
    return { id, label, locationId, tipTray, wells: points.map(w => w.well), points, bounds: deckBounds(points), kind: columns === 1 ? 'strip' : tipTray !== null ? 'rack' : 'plate' };
});
type RegionSeed = { id: string; label: string; locationId: number | null; layers: Record<string, number[][]> };
const regionSeeds: RegionSeed[] = [{"id":"WASTE_BIN","label":"Waste bin","locationId":6,"layers":{"outer":[[483.41989531129565,365.2567188616354],[333.0710119099148,365.2567188616354],[333.0710119099148,475.5240478559785],[483.41989531129565,475.5240478559785]],"opening":[[475.1698715808535,371.3085660177871],[341.3210149627247,371.3085660177871],[341.3210149627247,469.4747113188503],[475.1698715808535,469.4747113188503]],"inner_layer":[[459.211867570617,383.01118894108595],[357.2817484204124,383.01118894108595],[357.2817484204124,457.76706715750447],[459.211867570617,457.76706715750447]]}},{"id":"LOC_TROUGH","label":"Bulk reagent holder","locationId":16,"layers":{"outer":[[473.6141692442037,247.37150817877716],[336.9276798031826,247.37150817877716],[336.9276798031826,336.7556650493193],[473.6141692442037,336.7556650493193]],"opening":[[363.52130664909845,330.6269301855729],[362.2366467154048,332.45481774837134],[348.0999285498718,332.45481774837134],[348.0999285498718,255.66031688486913],[361.91140823843676,255.66031688486913],[363.03345927246255,257.4907150666911],[364.31811920615627,255.66031688486913],[395.8438575963734,255.66031688486913],[397.25047420481803,257.9457647647008],[398.8495375362038,255.66031688486913],[412.6691435342257,255.66031688486913],[412.6691435342257,332.45481774837134],[398.8603726154797,332.45481774837134],[397.730195271997,330.6269301855729],[396.4428265684843,332.45481774837134],[364.64335768312424,332.45481774837134],[363.52130664909845,330.6269301855729]]}},{"id":"LOC_OC_COVER_STORAGE","label":"Output cover storage","locationId":18,"layers":{"outer":[[448.6518835135472,103.9666442536217],[448.28395156559037,103.41945625403137],[447.8707740864734,102.9102969407696],[447.4156635180001,102.44098716643565],[446.921932301974,102.01334778362849],[446.39289288019893,101.62919964494682],[445.8318576944783,101.29036360299077],[445.242139186616,100.99866051035846],[444.6270497984156,100.75591121964916],[443.98990197168087,100.56393658346214],[443.33400814821533,100.42455745439636],[442.6626807698227,100.33959468505083],[441.9792322783067,100.31086912802479],[380.2964493288512,100.31086912802479],[379.6130008373352,100.33959468505054],[378.94167345894255,100.42455745439636],[378.28577963547707,100.56393658346214],[377.6486318087422,100.75591121964945],[377.03354242054195,100.99866051035788],[376.44382391267965,101.29036360299077],[375.88278872695906,101.62919964494711],[375.35374930518395,102.01334778362849],[374.86001808915785,102.44098716643565],[374.40490752068456,102.9102969407696],[373.9917300415676,103.41945625403137],[373.62379809361073,103.9666442536217],[351.3834124783896,103.9666442536217],[349.81392964863187,103.86652278650158],[348.30869222213806,103.5748641890705],[346.88146805568556,103.10472716722121],[345.5460250060512,102.46917042684706],[344.3161309300126,101.68125267383991],[343.20555368434634,100.75403261409515],[342.22806112582987,99.70056895350407],[341.39742111124053,98.53392039796029],[340.7274014973552,97.26714565335658],[340.23177014095097,95.91330342558624],[339.9242948988054,94.48545242054266],[339.8187436276952,92.99665134411853],[339.8187436276952,23.516368264522583],[339.92429489880544,22.027517789344174],[340.23177014095097,20.599530211275436],[340.7274014973552,19.24548167106213],[341.39742111124053,17.978448309452638],[342.22806112583,16.81150626719387],[343.20555368434634,15.757731685034223],[344.3161309300125,14.83020070372001],[345.5460250060513,14.041989463999045],[346.88146805568556,13.406174106618828],[348.3086922221381,12.935830772326561],[349.81392964863187,12.64403560186976],[351.3834124783896,12.543864735995925],[373.62379809361073,12.543864735995925],[373.9917300415677,13.091069171568563],[374.4049075206845,13.600343536708003],[374.86001808915785,14.069847909441862],[375.35374930518395,14.497742367800072],[375.8827887269592,14.882186989811416],[376.44382391267965,15.221341853505237],[377.03354242054195,15.513367036910026],[377.6486318087423,15.756422618054842],[378.28577963547707,15.94866867496905],[378.9416734589426,16.088265285681423],[379.61300083733516,16.173372528220725],[380.2964493288512,16.202150480616325],[441.9792322783067,16.202150480616325],[442.66268076982277,16.173372528220433],[443.33400814821533,16.088265285681715],[443.98990197168087,15.94866867496905],[444.6270497984156,15.756422618054842],[445.24213918661604,15.513367036910026],[445.8318576944783,15.221341853505237],[446.3928928801988,14.882186989811707],[446.921932301974,14.497742367800072],[447.4156635180001,14.069847909441862],[447.8707740864734,13.600343536708003],[448.2839515655903,13.091069171568854],[448.6518835135472,12.543864735995925],[470.89226912876836,12.543864735995925],[472.4617519585261,12.644035601869469],[473.9669893850198,12.935830772326561],[475.3942135514724,13.406174106618828],[476.7296566011066,14.041989463999343],[477.9595506771455,14.830200703719719],[479.0701279228116,15.757731685034223],[480.0476204813279,16.81150626719446],[480.8782604959174,17.978448309452638],[481.54828010980276,19.24548167106213],[482.04391146620685,20.599530211275436],[482.35138670835255,22.027517789344465],[482.45693797946274,23.516368264522583],[482.45693797946274,92.99665134411853],[482.3513867083526,94.48545242054236],[482.04391146620685,95.91330342558653],[481.54828010980276,97.26714565335658],[480.87826049591735,98.53392039796029],[480.047620481328,99.70056895350348],[479.0701279228116,100.75403261409515],[477.95955067714544,101.6812526738405],[476.7296566011066,102.46917042684706],[475.3942135514724,103.10472716722121],[473.9669893850198,103.5748641890705],[472.46175195852607,103.86652278650158],[470.89226912876836,103.9666442536217],[448.6518835135472,103.9666442536217]],"holder":[[479.5658948325824,18.031293352926525],[342.70869086006866,18.031293352926525],[342.70869086006866,98.48156934202564],[479.5658948325824,98.48156934202564]]}},{"id":"LOC_RC_COVER_STORAGE","label":"Reagent cover storage","locationId":20,"layers":{"outer":[[448.6518835135472,231.4672773252854],[448.28395156559037,230.92008932569507],[447.8707740864734,230.4109300124333],[447.4156635180001,229.94162023809935],[446.921932301974,229.5139808552922],[446.39289288019893,229.12983271661054],[445.8318576944783,228.79099667465448],[445.242139186616,228.49929358202218],[444.6270497984156,228.25654429131288],[443.98990197168087,228.06456965512587],[443.33400814821533,227.92519052606008],[442.6626807698227,227.84022775671454],[441.9792322783067,227.8115021996885],[380.2964493288512,227.8115021996885],[379.6130008373352,227.84022775671426],[378.94167345894255,227.92519052606008],[378.28577963547707,228.06456965512587],[377.6486318087422,228.25654429131316],[377.03354242054195,228.4992935820216],[376.44382391267965,228.79099667465448],[375.88278872695906,229.12983271661082],[375.35374930518395,229.5139808552922],[374.86001808915785,229.94162023809935],[374.40490752068456,230.4109300124333],[373.9917300415676,230.92008932569507],[373.62379809361073,231.4672773252854],[351.3834124783896,231.4672773252854],[349.81392964863187,231.3671558581653],[348.30869222213806,231.0754972607342],[346.88146805568556,230.60536023888494],[345.5460250060512,229.96980349851077],[344.3161309300126,229.18188574550362],[343.20555368434634,228.25466568575888],[342.22806112582987,227.2012020251678],[341.39742111124053,226.034553469624],[340.7274014973552,224.7677787250203],[340.23177014095097,223.41393649724995],[339.9242948988054,221.98608549220637],[339.8187436276952,220.49728441578225],[339.8187436276952,151.0170013361863],[339.92429489880544,149.52815086100787],[340.23177014095097,148.10016328293915],[340.7274014973552,146.74611474272584],[341.39742111124053,145.47908138111634],[342.22806112583,144.31213933885758],[343.20555368434634,143.25836475669794],[344.3161309300125,142.33083377538372],[345.5460250060513,141.54262253566276],[346.88146805568556,140.90680717828255],[348.3086922221381,140.43646384399028],[349.81392964863187,140.1446686735335],[351.3834124783896,140.04449780765964],[373.62379809361073,140.04449780765964],[373.9917300415677,140.59170224323228],[374.4049075206845,141.10097660837172],[374.86001808915785,141.57048098110556],[375.35374930518395,141.99837543946379],[375.8827887269592,142.38282006147512],[376.44382391267965,142.72197492516895],[377.03354242054195,143.01400010857373],[377.6486318087423,143.25705568971856],[378.28577963547707,143.44930174663276],[378.9416734589426,143.58889835734513],[379.61300083733516,143.67400559988442],[380.2964493288512,143.70278355228004],[441.9792322783067,143.70278355228004],[442.66268076982277,143.67400559988414],[443.33400814821533,143.58889835734544],[443.98990197168087,143.44930174663276],[444.6270497984156,143.25705568971856],[445.24213918661604,143.01400010857373],[445.8318576944783,142.72197492516895],[446.3928928801988,142.38282006147543],[446.921932301974,141.99837543946379],[447.4156635180001,141.57048098110556],[447.8707740864734,141.10097660837172],[448.2839515655903,140.59170224323256],[448.6518835135472,140.04449780765964],[470.89226912876836,140.04449780765964],[472.4617519585261,140.14466867353318],[473.9669893850198,140.43646384399028],[475.3942135514724,140.90680717828255],[476.7296566011066,141.54262253566304],[477.9595506771455,142.33083377538344],[479.0701279228116,143.25836475669794],[480.0476204813279,144.31213933885817],[480.8782604959174,145.47908138111634],[481.54828010980276,146.74611474272584],[482.04391146620685,148.10016328293915],[482.35138670835255,149.52815086100819],[482.45693797946274,151.0170013361863],[482.45693797946274,220.49728441578225],[482.3513867083526,221.9860854922061],[482.04391146620685,223.41393649725023],[481.54828010980276,224.7677787250203],[480.87826049591735,226.034553469624],[480.047620481328,227.2012020251672],[479.0701279228116,228.25466568575888],[477.95955067714544,229.18188574550422],[476.7296566011066,229.96980349851077],[475.3942135514724,230.60536023888494],[473.9669893850198,231.0754972607342],[472.46175195852607,231.3671558581653],[470.89226912876836,231.4672773252854],[448.6518835135472,231.4672773252854]],"holder":[[479.5658948325824,145.53192642459024],[342.70869086006866,145.53192642459024],[342.70869086006866,225.98220241368935],[479.5658948325824,225.98220241368935]]}}];
export const deckRegions = regionSeeds.map(region => {
    const layers = Object.entries(region.layers).map(([name, points]) => ({ name,
        points: points.map(([x, y]) => { const [px, py] = projectDeckPoint(x * stepsPerMm, y * stepsPerMm); return { x: px, y: py }; }) }));
    return { ...region, layers, bounds: deckBounds(layers[0].points) };
});
export const deckPark = { id: 'LOC_PARK', label: 'Park target', point: projectDeckPoint(1506,71) };
export const deckStations: BioXpDeckStation[] = [
    ...deckResources.map(({ id, label, locationId, tipTray, wells }) => ({ id, label, locationId, tipTray, wells })),
    ...deckRegions.map(({ id, label, locationId }) => ({ id, label, locationId, tipTray: null, wells: [] })),
    { id: deckPark.id, label: deckPark.label, locationId: null, tipTray: null, wells: [] },
];
export type DeckSelectionMode = 'well' | 'range' | 'row' | 'column';
export function selectedDeckWells(resource: DeckResource, well: DeckWell, mode: DeckSelectionMode, anchor?: string): string[] {
    const first = resource.points.find(w => w.well === anchor) ?? well;
    return resource.points.filter(p => mode === 'row' ? p.row === well.row : mode === 'column' ? p.column === well.column : mode === 'range' ?
        p.row >= Math.min(first.row, well.row) && p.row <= Math.max(first.row, well.row) && p.column >= Math.min(first.column, well.column) && p.column <= Math.max(first.column, well.column) : p.well === well.well).map(p => p.well);
}

/** OEM four-head line pitch (+Y); the live gun projection uses the same value. */
export const HEAD_CHANNEL_PITCH_STEPS = 4264;
/** Native catalog fields used to draw Bulk reagent holder positions. Coordinates come only from the robot catalog. */
export type HolderTarget = { target: string; label: string; xy?: { x: number; y: number } | null; holder_row?: string | null; well_number?: number | null };
export type HolderMarker = { target: string; label: string; kind: 'micro' | 'pcr'; row: string; short: string; x: number; y: number; channels: { x: number; y: number }[] };
const HOLDER_TARGETS_CACHE_KEY = 'bioxp.holderTargetsCache';

function validHolderTargets(targets: unknown): HolderTarget[] {
    if (!Array.isArray(targets)) return [];
    return targets.filter((item): item is HolderTarget => {
        if (!item || typeof item !== 'object') return false;
        const row = item as Record<string, unknown>;
        const xy = row.xy as Record<string, unknown> | null | undefined;
        return typeof row.target === 'string' && row.target.length > 0
            && typeof row.label === 'string'
            && !!xy && typeof xy === 'object'
            && typeof xy.x === 'number' && Number.isFinite(xy.x)
            && typeof xy.y === 'number' && Number.isFinite(xy.y)
            && (row.holder_row === undefined || row.holder_row === null || typeof row.holder_row === 'string')
            && (row.well_number === undefined || row.well_number === null || (typeof row.well_number === 'number' && Number.isFinite(row.well_number)));
    }).map(({ target, label, xy, holder_row, well_number }) => ({
        target,
        label,
        xy: { x: xy!.x, y: xy!.y },
        ...(holder_row !== undefined ? { holder_row } : {}),
        ...(well_number !== undefined ? { well_number } : {}),
    }));
}

/** Persist real robot-calibrated Bulk reagent holder coordinates for offline/preview reuse. */
export function cacheHolderTargets(targets: HolderTarget[]): void {
    const valid = validHolderTargets(targets);
    if (!valid.length) return;
    try {
        if (typeof localStorage === 'undefined') return;
        const serialized = JSON.stringify(valid);
        if (localStorage.getItem(HOLDER_TARGETS_CACHE_KEY) !== serialized) {
            localStorage.setItem(HOLDER_TARGETS_CACHE_KEY, serialized);
        }
    } catch {
        // Ignore storage quota or private-mode errors.
    }
}

/** Read previously cached real robot-calibrated Bulk reagent holder coordinates. */
export function readCachedHolderTargets(): HolderTarget[] {
    try {
        if (typeof localStorage === 'undefined') return [];
        const raw = localStorage.getItem(HOLDER_TARGETS_CACHE_KEY);
        if (!raw) return [];
        return validHolderTargets(JSON.parse(raw));
    } catch {
        return [];
    }
}
export function holderMarkers(targets: HolderTarget[]): HolderMarker[] {
    return targets.flatMap((target): HolderMarker[] => {
        const xy = target.xy, row = target.holder_row;
        if (!xy || !Number.isFinite(xy.x) || !Number.isFinite(xy.y) || typeof row !== 'string') return [];
        // Slot/gun options are head alignments, not additional physical rows.
        if (microSlot(target.target)) return [];
        const micro = row.startsWith('micro_');
        // A PCR row anchor is its well 1: listed in the dropdown, drawn once as well 1.
        if (!micro && target.well_number == null) return [];
        const [x, y] = projectDeckPoint(xy.x, xy.y);
        // Micro row anchor: the four channels sit over the row's four tubes.
        const channels = micro ? Array.from({ length: 4 }, (_, channel) => {
            const [cx, cy] = projectDeckPoint(xy.x, xy.y + channel * HEAD_CHANNEL_PITCH_STEPS);
            return { x: cx, y: cy };
        }) : [];
        return [{ target: target.target, label: target.label, kind: micro ? 'micro' : 'pcr', row, short: `${micro ? 'M' : 'P'}${row.slice(-1)}`, x, y, channels }];
    });
}

/** Native named holder targets (fixed robot catalog keys); coordinates stay robot-owned. */
export const HOLDER_TARGET_OPTIONS: { target: string; label: string }[] = ['MICRO', 'PCR'].flatMap(kind => [1, 2].flatMap(row =>
    (kind === 'MICRO' ? [0] : [0, 1, 2, 3, 4, 5, 6, 7, 8]).map(well => ({
        target: `LOC_TROUGH_${kind}_ROW_${row}${well ? `_WELL_${well}` : ''}`,
        label: `${kind === 'MICRO' ? 'Micro (4x)' : 'PCR (8x)'} row ${row}${well ? ` · well ${well}` : kind === 'PCR' ? ' · anchor (well 1)' : ''}`,
    })))).concat([1, 2].flatMap(row => [1, 2, 3, 4].flatMap(slot => [1, 2, 3, 4].map(gun => ({
        target: `LOC_TROUGH_MICRO_ROW_${row}_SLOT_${slot}_P${gun}`,
        label: `Micro row ${row} · tube slot ${slot} · pipette P${gun}`,
    })))));

export function microSlot(target: unknown) {
    const m = typeof target === 'string' && /^(LOC_TROUGH_MICRO_ROW_[12])_SLOT_([1-4])_P([1-4])$/.exec(target);
    return m ? { row: m[1], slot: Number(m[2]), channel: Number(m[3]) - 1 } : null;
}
