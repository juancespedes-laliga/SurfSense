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
