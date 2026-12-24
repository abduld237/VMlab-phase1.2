"use client";

/**
 * Every point of the review, at its place in the user's own photo.
 *
 * The photo itself is never changed: numbers, frames and arrows lie on top of it. What
 * the review wants elsewhere slides there, cut out of the photo along its outline, so the
 * shop sees its own display rearranged and nothing in the picture is invented. A thing
 * that is partly covered cannot be cut out whole, so it gets an arrow.
 *
 * The places come from the server in percent of the photo (graph/marks.py). The list
 * beside the photo says all of it in words, so the drawing is hidden from screen readers.
 */

import { useEffect, useId, useRef, useState, type ReactNode, type SVGProps } from "react";
import type { Analysis, MarkedPoint, PhotoBox, PhotoMark } from "@/lib/api";
import { Card, SectionHeader, cx } from "@/components/ui";
import { Info, Minus, MoveArrows, Plus, Rotate, Swap, Target } from "@/components/icons";

const KIND: Record<MarkedPoint["kind"], { label: string; icon: ReactNode }> = {
  move: { label: "Move", icon: <MoveArrows size={14} /> },
  take_away: { label: "Take away", icon: <Minus size={14} /> },
  add: { label: "Add", icon: <Plus size={14} /> },
  turn: { label: "Adjust in place", icon: <Rotate size={14} /> },
  replace: { label: "Replace or repair", icon: <Swap size={14} /> },
};

const VIOLET = "#5B3FD9";
const VEIL = "rgba(247, 243, 238, 0.74)";
/** The size of a number on the photo, in pixels. Two of them never lie on top of each other. */
const PIN = 26;

type Size = [number, number];
type Pin = { n: number; x: number; y: number; seen: boolean };
/** The part of the photo that is shown: how much larger, and its left and top edge in percent. */
type View = { zoom: number; left: number; top: number };

export default function MarkedPhoto({ photo: given, changes }: { photo: string; changes: NonNullable<Analysis["image_changes"]> }) {
  const { size, points } = changes;
  // Every time the page asks the server, the same photo gets a new address. One is enough.
  const [photo] = useState(given);
  /** The point that is looked at alone, or null for all of them. */
  const [chosen, setChosen] = useState<number | null>(null);
  const [plain, setPlain] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState<Size>([600, (600 * size[1]) / size[0]]);

  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const watch = new ResizeObserver(() => setShown([element.clientWidth, element.clientHeight]));
    watch.observe(element);
    return () => watch.disconnect();
  }, []);

  function choose(n: number | null) {
    setChosen(n);
    setPlain(false);
    // On a phone the list is below the photo, and the photo is what changes.
    frame.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  const current = points.find((point) => point.n === chosen);
  const view = closeUp(plain ? undefined : current);
  const slides = (point: MarkedPoint) => (chosen === null ? !point.alone : chosen === point.n);
  const pins = spread(
    points.flatMap((point) =>
      point.marks.map((mark) => {
        const box = mark.shape && mark.to && slides(point) ? mark.to : mark.at;
        const [x, y] = [(box[0] - view.left) * view.zoom, (box[1] - view.top) * view.zoom];
        const seen = x > -2 && y > -2 && x < 100 && y < 100;
        return { n: point.n, x: (x * shown[0]) / 100, y: (y * shown[1]) / 100, seen };
      }),
    ),
    shown,
  );

  return (
    <Card>
      <SectionHeader
        icon={<Target size={20} />}
        title="What to change, and where"
        sub="Every point of this review at its place in your photo."
        aside={
          <div className="flex rounded-full border border-line bg-cream p-0.5 text-xs font-semibold">
            {[false, true].map((value) => (
              <button
                key={String(value)}
                type="button"
                aria-pressed={plain === value}
                onClick={() => {
                  setPlain(value);
                  setChosen(null);
                }}
                className={cx("rounded-full px-3 py-1.5 transition", plain === value ? "bg-violet-600 text-white" : "text-ink-soft hover:text-violet-700")}
              >
                {value ? "Photo" : "Changes"}
              </button>
            ))}
          </div>
        }
      />

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(17rem,22rem)]">
        <div>
          <div ref={frame} className="relative mx-auto w-fit max-w-full select-none overflow-hidden rounded-2xl border border-line bg-cream-deep">
            <div
              className="origin-top-left transition-transform duration-700"
              style={{ transform: `scale(${view.zoom}) translate(${-view.left}%, ${-view.top}%)` }}
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={photo} alt="Your display as photographed" className="block max-h-[42rem] w-auto max-w-full" />
              {!plain && (
                <Drawing photo={photo} size={size} unit={size[0] / shown[0] / view.zoom} points={points} chosen={chosen} slides={slides} />
              )}
            </div>
            {!plain && (
              <>
                {pins.map((pin, index) => (
                  <button
                    // The place in the list of all marks stays the same, so a number glides along.
                    key={index}
                    type="button"
                    aria-hidden
                    tabIndex={-1}
                    onClick={() => choose(chosen === pin.n ? null : pin.n)}
                    className={cx(
                      "absolute flex -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-white bg-violet-600",
                      "text-xs font-bold text-white shadow-md transition-all duration-700 hover:bg-violet-800",
                      pin.seen ? chosen !== null && chosen !== pin.n && "opacity-45" : "pointer-events-none opacity-0",
                    )}
                    style={{ left: pin.x, top: pin.y, width: PIN, height: PIN }}
                  >
                    {pin.n}
                  </button>
                ))}
              </>
            )}
          </div>
          <p aria-live="polite" className="mx-auto mt-3 flex min-h-10 max-w-prose items-start justify-center gap-2 text-center text-sm text-ink-soft">
            {current ? (
              <span>
                <span className="font-semibold text-violet-700">{current.n}. </span>
                {current.caption}
                {current.marks.length === 0 && " (no single place in the photo)"}{" "}
                <button type="button" onClick={() => choose(null)} className="whitespace-nowrap font-semibold text-violet-700 underline underline-offset-2">
                  Show all
                </button>
              </span>
            ) : (
              <span className="text-ink-muted">{plain ? "Your photo without the marks." : "Choose a number to look at it alone."}</span>
            )}
          </p>
        </div>

        <ol className="space-y-1.5">
          {points.map((point) => (
            <Row key={point.n} point={point} open={point.n === chosen} onToggle={() => choose(point.n === chosen ? null : point.n)} />
          ))}
        </ol>
      </div>

      <p className="mt-3 flex items-start gap-2 text-xs leading-relaxed text-ink-muted">
        <Info size={15} className="mt-px shrink-0" />
        This is your own photo, unchanged. The marks lie on top of it, and what slides is cut out of the photo itself.
        They show where each change belongs, not how it will sell.
      </p>
    </Card>
  );
}

function Row({ point, open, onToggle }: { point: MarkedPoint; open: boolean; onToggle: () => void }) {
  const kind = KIND[point.kind];
  return (
    <li className={cx("rounded-2xl border transition", open ? "border-violet-300 bg-violet-50" : "border-transparent hover:bg-cream")}>
      <button type="button" aria-expanded={open} onClick={onToggle} className="flex w-full items-start gap-3 rounded-2xl px-3 py-2.5 text-left">
        <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-violet-600 text-xs font-bold text-white">
          {point.n}
        </span>
        <span className="min-w-0">
          <span className="block text-sm font-semibold leading-snug text-ink">{point.caption}</span>
          <span className="mt-1 flex items-center gap-1.5 text-xs text-ink-muted">
            {kind.icon} {kind.label}
            {point.action > 0 && " · Top action"}
          </span>
        </span>
      </button>
      {open && (
        <div className="space-y-2 px-3 pb-3 pl-12 text-sm leading-relaxed text-ink-soft">
          <p>{point.advice}</p>
          {point.why && (
            <p className="text-ink-muted">
              <span className="font-semibold">Seen: </span>
              {point.why}
            </p>
          )}
          {point.sources.length > 0 && <p className="text-xs text-ink-faint">Based on {point.sources.join(", ")}</p>}
        </div>
      )}
    </li>
  );
}

/** Everything that lies on the photo, drawn in the photo's own pixels. */
function Drawing({
  photo,
  size,
  unit,
  points,
  chosen,
  slides,
}: {
  photo: string;
  size: Size;
  /** How many of the photo's pixels one pixel on the screen is. All widths are given in it. */
  unit: number;
  points: MarkedPoint[];
  chosen: number | null;
  slides: (point: MarkedPoint) => boolean;
}) {
  // Used inside url(#...), where not every browser takes the signs React puts into it.
  const id = `marked${useId().replace(/\W/g, "")}`;
  const [width, height] = size;
  const current = points.find((point) => point.n === chosen);
  const seen = current ? [current] : points;

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="pointer-events-none absolute inset-0 h-full w-full" aria-hidden>
      <defs>
        <marker id={`${id}head`} viewBox="0 0 10 10" refX="7" refY="5" markerWidth={14 * unit} markerHeight={14 * unit} markerUnits="userSpaceOnUse" orient="auto-start-reverse">
          <path d="M1 1 9 5 1 9Z" fill={VIOLET} stroke="#fff" strokeWidth="0.8" />
        </marker>
        {current && (
          <mask id={`${id}light`}>
            <rect width={width} height={height} fill="#fff" />
            {current.marks.flatMap((mark) => [mark.at, mark.to]).map(
              (box, index) => box && <Frame key={index} box={box} size={size} unit={unit} room={7} fill="#000" />,
            )}
          </mask>
        )}
      </defs>

      {current && current.marks.length > 0 && (
        <rect width={width} height={height} fill="rgba(27, 30, 60, 0.55)" mask={`url(#${id}light)`} />
      )}

      {seen.map((point) => {
        const goes = slides(point);
        return (
          <g key={point.n}>
            {point.marks.map((mark, index) => (
              <Mark
                // Chosen again, it slides again.
                key={`${chosen}-${index}`}
                id={`${id}cut${point.n}-${index}`}
                head={`url(#${id}head)`}
                photo={photo}
                size={size}
                unit={unit}
                // "Take one away and push the other aside": then only the words say which one goes.
                look={point.kind === "add" ? "new" : point.kind === "take_away" && point.marks.length === 1 ? "gone" : "there"}
                mark={mark}
                slides={goes}
                framed={chosen !== null}
              />
            ))}
          </g>
        );
      })}
    </svg>
  );
}

function Mark({
  id,
  head,
  photo,
  size,
  unit,
  look,
  mark,
  slides,
  framed,
}: {
  id: string;
  head: string;
  photo: string;
  size: Size;
  unit: number;
  look: "new" | "gone" | "there";
  mark: PhotoMark;
  slides: boolean;
  /** Looked at alone. With all points at once, frames would be too much. */
  framed: boolean;
}) {
  if (mark.shape && mark.to && slides) {
    return <Sliding id={id} head={head} photo={photo} size={size} unit={unit} outline={outlineOf(mark.shape, size)} at={mark.at} to={mark.to} />;
  }
  const dashes = `${6 * unit} ${4 * unit}`;
  const veil = { new: "rgba(255, 255, 255, 0.55)", gone: VEIL, there: "none" }[look];
  return (
    <>
      {(framed || look !== "there") && (
        <>
          <Frame box={mark.at} size={size} unit={unit} fill={veil} stroke="#fff" strokeWidth={4.5 * unit} />
          <Frame box={mark.at} size={size} unit={unit} stroke={VIOLET} strokeWidth={2 * unit} strokeDasharray={look === "there" ? undefined : dashes} />
        </>
      )}
      {mark.to && (
        <>
          {framed && <Frame box={mark.to} size={size} unit={unit} stroke="#fff" strokeWidth={2.5 * unit} strokeDasharray={dashes} />}
          <Arrow from={middle(mark.at, size)} to={middle(mark.to, size)} head={head} unit={unit} least={32} />
        </>
      )}
    </>
  );
}

/** The thing itself, on its way from where it stands to where it should stand. */
function Sliding({
  id,
  head,
  photo,
  size,
  unit,
  outline,
  at,
  to,
}: {
  id: string;
  head: string;
  photo: string;
  size: Size;
  unit: number;
  outline: string;
  at: PhotoBox;
  to: PhotoBox;
}) {
  const [there, setThere] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setThere(true), 600);
    return () => clearTimeout(timer);
  }, []);

  // It stays as large as it is, and its foot comes down on the foot of the new place.
  const across = (((to[0] + to[2] - at[0] - at[2]) / 2) * size[0]) / 100;
  const down = ((to[3] - at[3]) * size[1]) / 100;
  const from = middle(at, size);
  const wide = ((at[2] - at[0]) * size[0]) / 100;
  const high = ((at[3] - at[1]) * size[1]) / 100;
  const apart = Math.abs(across) > wide || Math.abs(down) > high;

  return (
    <>
      <clipPath id={id}>
        <path d={outline} />
      </clipPath>
      <path d={outline} fill={VEIL} stroke={VIOLET} strokeWidth={1.5 * unit} strokeDasharray={`${5 * unit} ${4 * unit}`} />
      {apart && <Arrow from={from} to={edge(from, [from[0] + across, from[1] + down], wide, high)} head={head} unit={unit} />}
      <g
        style={{
          transform: there ? `translate(${across}px, ${down}px)` : "none",
          transition: "transform 900ms cubic-bezier(0.3, 0.7, 0.2, 1)",
          filter: `drop-shadow(0 ${unit}px ${3 * unit}px rgba(0, 0, 0, 0.45))`,
        }}
      >
        <image href={photo} width={size[0]} height={size[1]} preserveAspectRatio="none" clipPath={`url(#${id})`} />
        <path d={outline} fill="none" stroke="#fff" strokeWidth={2.5 * unit} strokeLinejoin="round" />
      </g>
    </>
  );
}

function Frame({ box, size, unit, room = 0, ...props }: { box: PhotoBox; size: Size; unit: number; room?: number } & SVGProps<SVGRectElement>) {
  const [x0, y0, x1, y1] = inPixels(box, size);
  const more = room * unit;
  return <rect x={x0 - more} y={y0 - more} width={x1 - x0 + 2 * more} height={y1 - y0 + 2 * more} rx={5 * unit} fill="none" {...props} />;
}

function Arrow({ from, to, head, unit, least = 0 }: { from: Size; to: Size; head: string; unit: number; least?: number }) {
  // A short way would be nothing but a tip. Then the arrow starts further back.
  const far = Math.hypot(to[0] - from[0], to[1] - from[1]) || 1;
  const longer = Math.max(1, (least * unit) / far);
  const [dx, dy] = [(to[0] - from[0]) * longer, (to[1] - from[1]) * longer];
  const [x, y] = [to[0] - dx, to[1] - dy];
  // Slightly bent, so that it is not taken for an edge in the photo.
  const line = `M${x} ${y} Q${x + dx / 2 - dy * 0.12} ${y + dy / 2 + dx * 0.12} ${to[0]} ${to[1]}`;
  return (
    <g fill="none" strokeLinecap="round">
      <path d={line} stroke="#fff" strokeWidth={5 * unit} />
      <path d={line} stroke={VIOLET} strokeWidth={2.5 * unit} markerEnd={head} />
    </g>
  );
}

// ---------------------------------------------------------------- geometry ---

const between = (value: number, least: number, most: number) => Math.min(Math.max(value, least), most);

/** Goes in on a point, so that a small thing in the photo of a whole shop front can be seen. */
function closeUp(point: MarkedPoint | undefined): View {
  const boxes = point?.marks.flatMap((mark) => (mark.to ? [mark.at, mark.to] : [mark.at])) ?? [];
  if (!boxes.length) return { zoom: 1, left: 0, top: 0 };
  const [x0, y0] = [0, 1].map((side) => Math.min(...boxes.map((box) => box[side])));
  const [x1, y1] = [2, 3].map((side) => Math.max(...boxes.map((box) => box[side])));
  const zoom = between(50 / Math.max(x1 - x0, y1 - y0), 1, 2.5);
  // Its middle in the middle of the frame, but never past an edge of the photo.
  const edgeAt = (middleAt: number) => between(middleAt - 50 / zoom, 0, 100 - 100 / zoom);
  return { zoom, left: edgeAt((x0 + x1) / 2), top: edgeAt((y0 + y1) / 2) };
}

function inPixels(box: PhotoBox, [wide, high]: Size): PhotoBox {
  return [(box[0] * wide) / 100, (box[1] * high) / 100, (box[2] * wide) / 100, (box[3] * high) / 100];
}

function middle(box: PhotoBox, size: Size): Size {
  const [x0, y0, x1, y1] = inPixels(box, size);
  return [(x0 + x1) / 2, (y0 + y1) / 2];
}

function outlineOf(shape: NonNullable<PhotoMark["shape"]>, [wide, high]: Size): string {
  return shape
    .map((piece) => `M${piece.map(([x, y]) => `${((x * wide) / 100).toFixed(1)} ${((y * high) / 100).toFixed(1)}`).join("L")}Z`)
    .join("");
}

/** Where the way to `to` meets a box of this size around it, so that the arrow ends there. */
function edge(from: Size, to: Size, wide: number, high: number): Size {
  const [dx, dy] = [to[0] - from[0], to[1] - from[1]];
  const share = Math.min(dx ? wide / 2 / Math.abs(dx) : Infinity, dy ? high / 2 / Math.abs(dy) : Infinity);
  return [to[0] - dx * share, to[1] - dy * share];
}

/** Numbers that would lie on top of each other are pushed apart, inside the photo. */
function spread(pins: Pin[], [wide, high]: Size): Pin[] {
  const out = pins.map((pin) => ({ ...pin }));
  const inside = (value: number, most: number) => between(value, PIN / 2 + 2, most - PIN / 2 - 2);
  const seen = out.filter((pin) => pin.seen);
  for (let round = 0; round < 40; round++) {
    let close = false;
    seen.forEach((a, i) =>
      seen.slice(i + 1).forEach((b) => {
        const [dx, dy] = [b.x - a.x || 0.1, b.y - a.y];
        const far = Math.hypot(dx, dy);
        if (far >= PIN + 1) return;
        close = true;
        const push = (PIN + 2 - far) / 2 / far;
        a.x -= dx * push;
        a.y -= dy * push;
        b.x += dx * push;
        b.y += dy * push;
      }),
    );
    seen.forEach((pin) => {
      pin.x = inside(pin.x, wide);
      pin.y = inside(pin.y, high);
    });
    if (!close) break;
  }
  return out;
}
