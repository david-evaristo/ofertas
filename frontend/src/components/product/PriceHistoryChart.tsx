import { useMemo, useState } from "react";

import type { PriceHistoryOut } from "../../api/types";
import {
  formatCurrencyBrl,
  formatShortDateSp,
  formatTimestampSp,
  parseDecimal,
} from "../../utils/format";

export interface PriceHistoryChartProps {
  history: PriceHistoryOut[];
  productName: string;
}

interface ChartPoint {
  id: number;
  x: number;
  y: number;
  price: number;
  collectedAt: string;
  previousPrice: number | null;
}

const SVG_WIDTH = 640;
const SVG_HEIGHT = 240;
const PADDING_LEFT = 64;
const PADDING_RIGHT = 24;
const PADDING_TOP = 24;
const PADDING_BOTTOM = 36;

/**
 * Responsive pure-SVG price history chart in tertiary teal (#00696B) with accessible summary table.
 */
export function PriceHistoryChart({ history, productName }: PriceHistoryChartProps) {
  const sorted = useMemo(() => {
    return [...history]
      .filter((entry) => parseDecimal(entry.current_price) !== null)
      .sort(
        (a, b) =>
          new Date(a.collected_at).getTime() - new Date(b.collected_at).getTime(),
      );
  }, [history]);

  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);

  const chartData = useMemo(() => {
    if (sorted.length < 2) {
      return null;
    }

    const prices = sorted.map((entry) => parseDecimal(entry.current_price) ?? 0);
    const minPrice = Math.min(...prices);
    const maxPrice = Math.max(...prices);
    const range = maxPrice - minPrice || Math.max(1, minPrice * 0.1);
    const yMin = Math.max(0, minPrice - range * 0.15);
    const yMax = maxPrice + range * 0.15;
    const ySpan = yMax - yMin || 1;

    const plotWidth = SVG_WIDTH - PADDING_LEFT - PADDING_RIGHT;
    const plotHeight = SVG_HEIGHT - PADDING_TOP - PADDING_BOTTOM;

    const points: ChartPoint[] = sorted.map((entry, idx) => {
      const price = parseDecimal(entry.current_price) ?? 0;
      const x =
        PADDING_LEFT +
        (sorted.length === 1 ? plotWidth / 2 : (idx / (sorted.length - 1)) * plotWidth);
      const y = PADDING_TOP + ((yMax - price) / ySpan) * plotHeight;
      return {
        id: entry.id,
        x,
        y,
        price,
        collectedAt: entry.collected_at,
        previousPrice: parseDecimal(entry.previous_price),
      };
    });

    const polylinePoints = points.map((pt) => `${pt.x},${pt.y}`).join(" ");
    const yTicks = [yMax, (yMax + yMin) / 2, yMin].map((val) => ({
      value: val,
      y: PADDING_TOP + ((yMax - val) / ySpan) * plotHeight,
    }));

    return { points, polylinePoints, yTicks };
  }, [sorted]);

  if (sorted.length === 0) {
    return (
      <div className="rounded-md border border-outline-variant bg-surface-container-low p-6 text-sm text-on-surface-variant">
        Ainda não há histórico de preços registrado para este produto.
      </div>
    );
  }

  if (sorted.length === 1 || !chartData) {
    const only = sorted[0];
    return (
      <div className="space-y-3 rounded-md border border-outline-variant bg-surface-container-low p-5">
        <p className="text-sm text-on-surface-variant">
          Apenas 1 registro de preço disponível até o momento; o gráfico será exibido quando houver
          novas coletas.
        </p>
        <p className="font-mono-tabular text-base font-bold text-on-surface">
          {formatCurrencyBrl(only.current_price)} em {formatTimestampSp(only.collected_at)}
        </p>
      </div>
    );
  }

  const activePoint =
    selectedIndex !== null && chartData.points[selectedIndex]
      ? chartData.points[selectedIndex]
      : chartData.points[chartData.points.length - 1];

  return (
    <figure className="space-y-4 rounded-md border border-outline-variant bg-surface-container-lowest p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <figcaption className="font-display text-lg text-on-surface">
          Histórico de preços
        </figcaption>
        <div className="rounded-sm border border-outline-variant bg-surface-container-low px-3 py-1 text-xs">
          <span className="font-mono-tabular font-bold text-tertiary">
            {formatCurrencyBrl(activePoint.price)}
          </span>{" "}
          <span className="text-on-surface-variant">
            em {formatTimestampSp(activePoint.collectedAt)}
          </span>
        </div>
      </div>

      <div className="w-full overflow-x-auto">
        <svg
          role="img"
          aria-label={`Gráfico de histórico de preços de ${productName}`}
          viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
          className="h-auto w-full min-w-[360px]"
        >
          {chartData.yTicks.map((tick, index) => (
            <g key={index}>
              <line
                x1={PADDING_LEFT}
                y1={tick.y}
                x2={SVG_WIDTH - PADDING_RIGHT}
                y2={tick.y}
                stroke="#CBC7AD"
                strokeDasharray="4 4"
                strokeWidth="1"
              />
              <text
                x={PADDING_LEFT - 8}
                y={tick.y + 4}
                textAnchor="end"
                fill="#494734"
                fontSize="11"
                fontFamily="Spline Sans Mono, monospace"
              >
                {formatCurrencyBrl(tick.value)}
              </text>
            </g>
          ))}

          <polyline
            fill="none"
            stroke="#00696B"
            strokeWidth="2.5"
            strokeLinejoin="round"
            strokeLinecap="round"
            points={chartData.polylinePoints}
          />

          {chartData.points.map((point, index) => {
            const isSelected = point.id === activePoint.id;
            return (
              <g key={point.id}>
                <circle
                  cx={point.x}
                  cy={point.y}
                  r={isSelected ? 6 : 4.5}
                  fill={isSelected ? "#F8ED43" : "#00696B"}
                  stroke="#00696B"
                  strokeWidth="2"
                  className="cursor-pointer"
                  onClick={() => setSelectedIndex(index)}
                  onMouseEnter={() => setSelectedIndex(index)}
                >
                  <title>
                    {`${formatCurrencyBrl(point.price)} em ${formatTimestampSp(point.collectedAt)}`}
                  </title>
                </circle>
                {(index === 0 ||
                  index === chartData.points.length - 1 ||
                  index === Math.floor(chartData.points.length / 2)) && (
                  <text
                    x={point.x}
                    y={SVG_HEIGHT - 10}
                    textAnchor="middle"
                    fill="#494734"
                    fontSize="11"
                    fontFamily="Spline Sans Mono, monospace"
                  >
                    {formatShortDateSp(point.collectedAt)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      </div>

      <div className="overflow-x-auto border-t border-outline-variant pt-4">
        <table className="w-full border-collapse text-left text-sm">
          <caption className="visually-hidden">
            Tabela de histórico de preços de {productName}
          </caption>
          <thead>
            <tr className="border-b border-outline-variant text-xs font-bold tracking-wide text-on-surface-variant uppercase">
              <th scope="col" className="py-2 pr-4">
                Data da coleta
              </th>
              <th scope="col" className="py-2 pr-4">
                Preço
              </th>
              <th scope="col" className="py-2">
                Preço anterior
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-outline-variant/60">
            {[...sorted].reverse().map((entry) => (
              <tr key={entry.id}>
                <td className="font-mono-tabular py-2 pr-4 text-xs text-on-surface-variant">
                  {formatTimestampSp(entry.collected_at)}
                </td>
                <td className="font-mono-tabular py-2 pr-4 font-bold text-on-surface">
                  {formatCurrencyBrl(entry.current_price)}
                </td>
                <td className="font-mono-tabular py-2 text-on-surface-variant">
                  {entry.previous_price ? formatCurrencyBrl(entry.previous_price) : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
