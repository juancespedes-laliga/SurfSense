import { buildBackendUrl } from "@/lib/env-config";

/** Path the backend serves figures saved from the user's documents under. */
export const FIGURES_PATH_PREFIX = "/api/v1/figuras/";

/**
 * Figures arrive as backend-relative links (`/api/v1/figuras/<hash>.png`)
 * inside answers and chunks; point them at the backend origin.
 */
export function resolveFigureSrc(src: string): { src: string; isFigure: boolean } {
	if (!src.startsWith(FIGURES_PATH_PREFIX)) return { src, isFigure: false };
	return { src: buildBackendUrl(src), isFigure: true };
}

// A figure line the backend attached to an answer, tagged with the citation
// it belongs to: ![caption](/api/v1/figuras/<hash>.png "cita:<payload>")
const TAGGED_FIGURE_LINE = /^!\[[^\]\n]*\]\(\/api\/v1\/figuras\/[0-9a-f]{64}\.png "cita:([^"\n]+)"\)\s*$/;
const FENCE = /^\s*(```|~~~)/;

/**
 * Move each tagged figure right under the block (paragraph, list, table) that
 * cites its excerpt, instead of the end of the answer where it is streamed.
 * Untagged figures and figures whose citation is not found stay where they are.
 */
export function placeFiguresNearCitations(markdown: string): string {
	return groupFigureRuns(placeTaggedFigures(markdown));
}

// Any figure line, tagged or not: ![caption](/api/v1/figuras/<hash>.png ...)
const FIGURE_LINE = /^!\[[^\]\n]*\]\(\/api\/v1\/figuras\/[0-9a-f]{64}\.png(?: "[^"\n]*")?\)\s*$/;

/**
 * Join figures that follow one another (separated only by blank lines) into a
 * single paragraph, which the chat renders as one gallery of thumbnails
 * instead of a tall column of separate images.
 */
export function groupFigureRuns(markdown: string): string {
	if (!markdown.includes(FIGURES_PATH_PREFIX)) return markdown;
	const lines = markdown.split("\n");
	const out: string[] = [];
	let inFence = false;
	let lastWasFigure = false;
	for (const line of lines) {
		if (FENCE.test(line)) inFence = !inFence;
		const isFigure = !inFence && FIGURE_LINE.test(line.trim());
		if (isFigure && lastWasFigure) {
			// Drop the blank lines between this figure and the previous one.
			while (out.length > 0 && out[out.length - 1].trim() === "") out.pop();
			out.push(line.trim());
		} else {
			out.push(isFigure ? line.trim() : line);
		}
		if (isFigure) lastWasFigure = true;
		else if (inFence || line.trim() !== "") lastWasFigure = false;
	}
	return out.join("\n");
}

function placeTaggedFigures(markdown: string): string {
	if (!markdown.includes('"cita:')) return markdown;

	const lines = markdown.split("\n");
	const figures: { line: string; payload: string }[] = [];
	const kept: string[] = [];
	let inFence = false;
	for (const line of lines) {
		if (FENCE.test(line)) inFence = !inFence;
		const match = inFence ? null : TAGGED_FIGURE_LINE.exec(line.trim());
		if (match) figures.push({ line: line.trim(), payload: match[1] });
		else kept.push(line);
	}
	if (figures.length === 0) return markdown;

	// Blocks are separated by blank lines (outside code fences).
	const blocks: string[][] = [[]];
	inFence = false;
	for (const line of kept) {
		if (FENCE.test(line)) inFence = !inFence;
		if (!inFence && line.trim() === "") {
			if (blocks[blocks.length - 1].length > 0) blocks.push([]);
		} else {
			blocks[blocks.length - 1].push(line);
		}
	}
	if (blocks[blocks.length - 1].length === 0) blocks.pop();

	const after = new Map<number, string[]>();
	const unplaced: string[] = [];
	for (const figure of figures) {
		const marker = `citation:${figure.payload}`;
		const index = blocks.findIndex((block) => block.some((line) => line.includes(marker)));
		if (index === -1) unplaced.push(figure.line);
		else after.set(index, [...(after.get(index) ?? []), figure.line]);
	}

	const out: string[] = [];
	blocks.forEach((block, index) => {
		out.push(block.join("\n"));
		const placed = after.get(index);
		// All figures of one block in one paragraph: a single gallery.
		if (placed) out.push(placed.join("\n"));
	});
	if (unplaced.length > 0) out.push(unplaced.join("\n"));
	return out.join("\n\n");
}
