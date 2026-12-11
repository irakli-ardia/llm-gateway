import type { Day } from "./usage-api";

const BAR = 24;
const GAP = 6;
const HEIGHT = 120;

/** One bar per UTC day. The same numbers sit in a table so nothing depends on sight or hover. */
export function DailyChart({ series }: { series: Day[] }) {
  const max = Math.max(1, ...series.map((d) => d.requests));
  const width = series.length * (BAR + GAP);
  return (
    <figure>
      <svg
        role="img"
        aria-label="Requests per day"
        viewBox={`0 0 ${width} ${HEIGHT + 16}`}
        width="100%"
        preserveAspectRatio="xMinYMid meet"
      >
        {series.map((d, i) => {
          const h = (d.requests / max) * HEIGHT;
          const x = i * (BAR + GAP);
          return (
            <g key={d.date}>
              <rect x={x} y={HEIGHT - h} width={BAR} height={h} fill="currentColor" />
              <text x={x + BAR / 2} y={HEIGHT - h - 2} textAnchor="middle" fontSize="9">
                {d.requests}
              </text>
              <text x={x + BAR / 2} y={HEIGHT + 12} textAnchor="middle" fontSize="8">
                {d.date.slice(5)}
              </text>
            </g>
          );
        })}
      </svg>
      <details>
        <summary>Show as table</summary>
        <table>
          <caption>Requests per UTC day</caption>
          <thead>
            <tr>
              <th scope="col">Date</th>
              <th scope="col">Requests</th>
            </tr>
          </thead>
          <tbody>
            {series.map((d) => (
              <tr key={d.date}>
                <td>{d.date}</td>
                <td>{d.requests}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
