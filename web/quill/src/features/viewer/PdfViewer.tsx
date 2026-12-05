/** PDF.js viewer: pages render as they scroll into view, with a text layer for highlights. */
import { ErrorState, LoadingRows } from "@triage/ui";
import "pdfjs-dist/web/pdf_viewer.css";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { useEffect, useRef, useState } from "react";

import { matchingItems } from "./highlight";

export interface Target {
  page: number;
  snippet: string;
  /** Changes on every click so re-clicking the same citation scrolls again. */
  nonce: number;
}

async function loadPdf(
  url: string,
  onTask: (destroy: () => Promise<void>) => void,
): Promise<PDFDocumentProxy> {
  const pdfjs = await import("pdfjs-dist");
  pdfjs.GlobalWorkerOptions.workerSrc = new URL(
    "pdfjs-dist/build/pdf.worker.min.mjs",
    import.meta.url,
  ).toString();
  const task = pdfjs.getDocument({ url, withCredentials: true });
  onTask(() => task.destroy());
  return task.promise;
}

export function PdfViewer({ url, target }: { url: string; target: Target | null }) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let destroy: (() => Promise<void>) | null = null;
    loadPdf(url, (d) => {
      destroy = d;
    })
      .then((doc) => {
        if (!cancelled) setPdf(doc);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err);
      });
    return () => {
      cancelled = true;
      if (destroy) void destroy();
    };
  }, [url, attempt]);

  if (error)
    return (
      <ErrorState
        error={error}
        title="The PDF could not be shown"
        onRetry={() => {
          setError(null);
          setAttempt((a) => a + 1);
        }}
      />
    );
  if (!pdf) return <LoadingRows rows={8} />;
  return (
    <div className="flex flex-col items-center gap-4">
      {Array.from({ length: pdf.numPages }, (_, i) => (
        <PdfPage key={i} pdf={pdf} number={i + 1} target={target?.page === i + 1 ? target : null} />
      ))}
    </div>
  );
}

function PdfPage({ pdf, number, target }: { pdf: PDFDocumentProxy; number: number; target: Target | null }) {
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const layer = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(number <= 2);
  const [items, setItems] = useState<HTMLElement[]>([]);
  const [size, setSize] = useState<{ w: number; h: number }>({ w: 612, h: 792 });

  useEffect(() => {
    const el = box.current;
    if (!el || visible) return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) setVisible(true);
      },
      { rootMargin: "600px" },
    );
    io.observe(el);
    return () => {
      io.disconnect();
    };
  }, [visible]);

  useEffect(() => {
    if (!visible && !target) return;
    const run = { cancelled: false };
    const stopped = () => run.cancelled; // read through a call: the flag changes across awaits
    void (async () => {
      const pdfjs = await import("pdfjs-dist");
      const page = await pdf.getPage(number);
      const width = Math.min(box.current?.parentElement?.clientWidth ?? 800, 900);
      const viewport = page.getViewport({ scale: width / page.getViewport({ scale: 1 }).width });
      if (stopped() || !canvas.current || !layer.current) return;
      setSize({ w: viewport.width, h: viewport.height });
      const ratio = window.devicePixelRatio || 1;
      canvas.current.width = Math.floor(viewport.width * ratio);
      canvas.current.height = Math.floor(viewport.height * ratio);
      canvas.current.style.width = `${String(viewport.width)}px`;
      canvas.current.style.height = `${String(viewport.height)}px`;
      await page.render({
        canvas: canvas.current,
        viewport,
        transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0],
      }).promise;
      layer.current.replaceChildren();
      layer.current.style.setProperty("--scale-factor", String(viewport.scale));
      const text = new pdfjs.TextLayer({
        textContentSource: page.streamTextContent(),
        container: layer.current,
        viewport,
      });
      await text.render();
      if (!stopped()) setItems(text.textDivs);
    })();
    return () => {
      run.cancelled = true;
    };
  }, [pdf, number, visible, target]);

  useEffect(() => {
    for (const el of items) el.classList.remove("quill-hit");
    if (!target) return;
    box.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    const hits = matchingItems(
      items.map((el) => el.textContent),
      target.snippet,
    );
    for (const i of hits) items[i]?.classList.add("quill-hit");
    items[hits[0] ?? -1]?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [items, target]);

  return (
    <div
      ref={box}
      className="relative border border-border bg-white shadow-sm"
      style={{ width: size.w, height: size.h }}
      aria-label={`Page ${String(number)}`}
    >
      <canvas ref={canvas} />
      <div ref={layer} className="textLayer absolute inset-0" />
    </div>
  );
}
