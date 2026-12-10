export function EquitySparkline({
  points,
  benchmarkPoints,
  height = 56,
  stroke = "#14b8a6",
  fillId = "sparkGrad",
}: {
  points: number[];
  benchmarkPoints?: number[];
  height?: number;
  stroke?: string;
  fillId?: string;
}) {
  if (points.length < 2) return null;
  const width = 260;
  const allPoints =
    benchmarkPoints && benchmarkPoints.length >= 2 ? [...points, ...benchmarkPoints] : points;
  const min = Math.min(...allPoints);
  const max = Math.max(...allPoints);
  const range = max - min || 1;
  const coords = points.map((p, idx) => {
    const x = (idx / (points.length - 1)) * width;
    const y = max === min ? height / 2 : height - 6 - ((p - min) / range) * (height - 12);
    return { x, y };
  });
  const lineD = coords.map((c, i) => `${i === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const areaD = `${lineD} L${width},${height} L0,${height} Z`;

  let benchLineD = "";
  if (benchmarkPoints && benchmarkPoints.length >= 2) {
    const bCoords = benchmarkPoints.map((p, idx) => {
      const x = (idx / (benchmarkPoints.length - 1)) * width;
      const y = max === min ? height / 2 : height - 6 - ((p - min) / range) * (height - 12);
      return { x, y };
    });
    benchLineD = bCoords
      .map((c, i) => `${i === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`)
      .join(" ");
  }

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="w-full overflow-visible" style={{ height }}>
      <defs>
        <linearGradient id={fillId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={stroke} stopOpacity="0.32" />
          <stop offset="100%" stopColor={stroke} stopOpacity="0.0" />
        </linearGradient>
      </defs>
      <path d={areaD} fill={`url(#${fillId})`} />
      {benchLineD && (
        <path
          d={benchLineD}
          fill="none"
          stroke="#94a3b8"
          strokeWidth="1.4"
          strokeDasharray="4 3"
          strokeLinecap="round"
        />
      )}
      <path d={lineD} fill="none" stroke={stroke} strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}
