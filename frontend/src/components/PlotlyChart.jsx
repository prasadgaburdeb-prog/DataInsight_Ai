import { useEffect, useRef } from 'react';
import Plotly from 'plotly.js-basic-dist-min';

const ALLOWED_TRACE_TYPES = new Set(['bar', 'scatter', 'histogram']);

function isValidChartSpec(chart) {
  if (!chart || !Array.isArray(chart.data) || chart.data.length === 0) {
    return false;
  }
  return chart.data.every(
    (trace) =>
      trace &&
      typeof trace === 'object' &&
      ALLOWED_TRACE_TYPES.has(String(trace.type || '').toLowerCase())
  );
}

export default function PlotlyChart({ chart }) {
  const containerRef = useRef(null);
  const valid = isValidChartSpec(chart);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !valid) return undefined;

    const layout = {
      ...(chart.layout || {}),
      autosize: true,
    };
    const config = {
      responsive: true,
      displaylogo: false,
      modeBarButtonsToRemove: ['lasso2d', 'select2d'],
    };

    Plotly.react(el, chart.data, layout, config);

    let resizeObserver;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        if (containerRef.current) {
          Plotly.Plots.resize(containerRef.current);
        }
      });
      resizeObserver.observe(el);
    }

    return () => {
      if (resizeObserver) resizeObserver.disconnect();
      if (el) Plotly.purge(el);
    };
  }, [chart, valid]);

  if (!valid) {
    return null;
  }

  return (
    <div
      className="chart-card"
      role="figure"
      aria-label={chart.title || 'Data chart'}
    >
      {chart.title && (
        <div className="chart-card-header">
          <span className="chart-card-title">{chart.title}</span>
        </div>
      )}
      <div ref={containerRef} className="chart-canvas" />
      {Array.isArray(chart.notes) && chart.notes.length > 0 && (
        <ul className="chart-notes">
          {chart.notes.map((note, idx) => (
            <li key={idx}>{note}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
