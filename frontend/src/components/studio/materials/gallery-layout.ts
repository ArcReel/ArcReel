export const skeletonTiles = [16 / 9, 3 / 4, 1, 4 / 3, 9 / 16, 4 / 3, 16 / 9, 1, 3 / 4, 16 / 9, 1, 4 / 3].map((ratio, skeleton) => ({ ratio, skeleton }));

export function galleryColumns(width: number) {
  return width >= 1280 ? 5 : width >= 980 ? 4 : width >= 680 ? 3 : width >= 420 ? 2 : 1;
}

// All tiles share a grid row so changing columns never reparents a keyed preview.
// Percentage margins resolve against column width. Audio and gaps use fixed rems.
export function masonry<T extends { ratio: number }>(tiles: T[], count: number) {
  const columns = Array.from({ length: count }, (_, i) => ({ index: i + 1, height: 0, relative: 0, fixed: 0 }));
  return tiles.map((tile) => {
    const column = columns.reduce((a, b) => (a.height <= b.height ? a : b));
    const style = {
      gridColumn: column.index,
      gridRow: 1,
      marginTop: `calc(${column.relative * 100}% + ${column.fixed}rem)`,
      aspectRatio: tile.ratio || undefined,
    };
    column.height += tile.ratio ? 1 / tile.ratio : 0.68;
    if (tile.ratio) column.relative += 1 / tile.ratio;
    else column.fixed += 11; // h-44 waveform
    column.fixed += 0.875; // gap-3.5
    return { tile, style };
  });
}
