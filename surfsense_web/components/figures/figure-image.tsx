"use client";

import { ExternalLinkIcon, MaximizeIcon, MinusIcon, PlusIcon, XIcon } from "lucide-react";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";

const ZOOM_STEPS = [1, 1.5, 2, 3, 4];

// True inside a FigureGallery: figures render as equal-size tiles.
const InGalleryContext = createContext(false);

/**
 * Several figures that follow one another, shown as a tidy grid of
 * equal-size thumbnails instead of a tall column of separate images. A single
 * figure keeps its larger size so a flowchart stays readable.
 */
export function FigureGallery({ count, children }: { count: number; children: ReactNode }) {
	if (count <= 1) return <span className="block">{children}</span>;
	return (
		<InGalleryContext.Provider value={true}>
			<span
				className={cn(
					"my-4 grid gap-3",
					count === 2 ? "grid-cols-2" : "grid-cols-2 sm:grid-cols-3"
				)}
			>
				{children}
			</span>
		</InGalleryContext.Provider>
	);
}

interface FigureImageProps {
	/** Absolute URL of the figure (already resolved against the backend). */
	src: string;
	alt?: string;
	className?: string;
}

/**
 * A figure from the user's documents: a thumbnail with its caption that opens a
 * full-screen viewer on click, with zoom in/out so flowcharts can be read.
 *
 * Plain <img> on purpose: figures come from the backend origin (often plain
 * http://localhost), which next/image's remotePatterns do not allow.
 */
export function FigureImage({ src, alt, className }: FigureImageProps) {
	const [open, setOpen] = useState(false);
	const [failed, setFailed] = useState(false);
	const inGallery = useContext(InGalleryContext);
	const caption = alt && alt !== "Figura" ? alt : undefined;

	if (failed) return null;

	if (inGallery) {
		return (
			<span className={cn("flex min-w-0 flex-col", className)}>
				<button
					type="button"
					onClick={() => setOpen(true)}
					className="group relative flex h-40 w-full cursor-zoom-in items-center justify-center overflow-hidden rounded-xl border border-border bg-white p-2 shadow-sm transition-shadow hover:shadow-md"
					aria-label={`Ampliar ${caption ?? "figura"}`}
					title="Clic para ampliar"
				>
					{/* biome-ignore lint/performance/noImgElement: backend-served figure, see component docs */}
					<img
						src={src}
						alt={alt || "Figura"}
						loading="lazy"
						onError={() => setFailed(true)}
						className="max-h-full max-w-full object-contain"
					/>
					<span className="pointer-events-none absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-md bg-black/60 px-2 py-1 text-[11px] font-medium text-white opacity-0 transition-opacity group-hover:opacity-100">
						<MaximizeIcon className="size-3" />
						Ampliar
					</span>
				</button>
				{caption && (
					<span className="mt-1.5 line-clamp-2 text-xs text-muted-foreground" title={caption}>
						{caption}
					</span>
				)}
				{open && <FigureViewer src={src} alt={alt} onClose={() => setOpen(false)} />}
			</span>
		);
	}

	return (
		// Spans, not <figure>: markdown wraps a lone image in a <p>.
		<span className={cn("my-4 block w-fit max-w-full", className)}>
			<button
				type="button"
				onClick={() => setOpen(true)}
				className="group relative block cursor-zoom-in overflow-hidden rounded-xl border border-border bg-white"
				aria-label={`Ampliar ${caption ?? "figura"}`}
				title="Clic para ampliar"
			>
				{/* biome-ignore lint/performance/noImgElement: backend-served figure, see component docs */}
				<img
					src={src}
					alt={alt || "Figura"}
					loading="lazy"
					onError={() => setFailed(true)}
					className="block max-h-[22rem] w-auto max-w-full object-contain"
				/>
				<span className="pointer-events-none absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-md bg-black/60 px-2 py-1 text-[11px] font-medium text-white opacity-0 transition-opacity group-hover:opacity-100">
					<MaximizeIcon className="size-3" />
					Ampliar
				</span>
			</button>
			{caption && (
				<span className="mt-1.5 block max-w-lg text-xs text-muted-foreground">{caption}</span>
			)}
			{open && <FigureViewer src={src} alt={alt} onClose={() => setOpen(false)} />}
		</span>
	);
}

function FigureViewer({
	src,
	alt,
	onClose,
}: {
	src: string;
	alt?: string;
	onClose: () => void;
}) {
	const [step, setStep] = useState(0);
	const [natural, setNatural] = useState<{ w: number; h: number } | null>(null);
	const zoom = ZOOM_STEPS[step];
	// 100% = the whole figure fitted to the screen; zoom multiplies that size.
	const fitWidth = natural
		? Math.min(
				natural.w,
				window.innerWidth - 32,
				((window.innerHeight - 110) * natural.w) / natural.h
			)
		: undefined;
	const zoomIn = useCallback(() => setStep((s) => Math.min(s + 1, ZOOM_STEPS.length - 1)), []);
	const zoomOut = useCallback(() => setStep((s) => Math.max(s - 1, 0)), []);

	useEffect(() => {
		const onKey = (e: KeyboardEvent) => {
			if (e.key === "Escape") onClose();
			else if (e.key === "+" || e.key === "=") zoomIn();
			else if (e.key === "-") zoomOut();
		};
		document.addEventListener("keydown", onKey);
		const overflow = document.body.style.overflow;
		document.body.style.overflow = "hidden";
		return () => {
			document.removeEventListener("keydown", onKey);
			document.body.style.overflow = overflow;
		};
	}, [onClose, zoomIn, zoomOut]);

	const button =
		"inline-flex size-9 items-center justify-center rounded-lg bg-white/10 text-white transition-colors hover:bg-white/20 disabled:opacity-40";

	return createPortal(
		<div
			className="fixed inset-0 z-[100] flex flex-col bg-black/90"
			role="dialog"
			aria-modal="true"
			aria-label={alt || "Figura"}
		>
			<div className="flex shrink-0 items-center gap-2 px-4 py-3">
				<p className="min-w-0 flex-1 truncate text-sm text-white/90">{alt || "Figura"}</p>
				<button
					type="button"
					className={button}
					onClick={zoomOut}
					disabled={step === 0}
					aria-label="Alejar"
				>
					<MinusIcon className="size-4" />
				</button>
				<span className="w-12 text-center text-xs tabular-nums text-white/80">
					{Math.round(zoom * 100)}%
				</span>
				<button
					type="button"
					className={button}
					onClick={zoomIn}
					disabled={step === ZOOM_STEPS.length - 1}
					aria-label="Acercar"
				>
					<PlusIcon className="size-4" />
				</button>
				<a
					href={src}
					target="_blank"
					rel="noopener noreferrer"
					className={button}
					aria-label="Abrir en una pestaña nueva"
					title="Abrir en una pestaña nueva"
				>
					<ExternalLinkIcon className="size-4" />
				</a>
				<button type="button" className={button} onClick={onClose} aria-label="Cerrar">
					<XIcon className="size-4" />
				</button>
			</div>
			{/* Click on the backdrop closes; click on the image toggles zoom. */}
			{/* biome-ignore lint/a11y/useKeyWithClickEvents: Escape and the toolbar cover keyboard use */}
			<div
				className="min-h-0 flex-1 overflow-auto"
				onClick={(e) => {
					if (e.target === e.currentTarget) onClose();
				}}
			>
				<div
					className={cn(
						"flex min-h-full min-w-full p-4",
						zoom === 1 ? "items-center justify-center" : "items-start justify-start"
					)}
				>
					{/* biome-ignore lint/performance/noImgElement: see FigureImage */}
					{/* biome-ignore lint/a11y/useKeyWithClickEvents: zoom also on +/- keys and buttons */}
					<img
						src={src}
						alt={alt || "Figura"}
						onLoad={(e) =>
							setNatural({
								w: e.currentTarget.naturalWidth,
								h: e.currentTarget.naturalHeight,
							})
						}
						onClick={() => setStep((s) => (s === 0 ? 2 : 0))}
						className={cn(
							"h-auto max-w-none rounded-md bg-white",
							zoom === 1 ? "cursor-zoom-in" : "cursor-zoom-out"
						)}
						style={fitWidth ? { width: `${Math.round(fitWidth * zoom)}px` } : undefined}
					/>
				</div>
			</div>
			<p className="shrink-0 pb-3 text-center text-[11px] text-white/50">
				Clic en la imagen para acercar o alejar · rueda o barras para moverte · Esc para cerrar
			</p>
		</div>,
		document.body
	);
}
