"use client";

import { CheckIcon, CopyIcon, FileTextIcon } from "lucide-react";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";

/** Links in answers whose href starts with this open the source modal. */
export const SOURCE_HREF_PREFIX = "#fuente:";

export function sourcePathFromHref(href: string | undefined): string | null {
	if (!href?.startsWith(SOURCE_HREF_PREFIX)) return null;
	try {
		return decodeURIComponent(href.slice(SOURCE_HREF_PREFIX.length));
	} catch {
		return null;
	}
}

/**
 * A cited document's name in the "Fuente(s)" line of an answer. Clicking it
 * opens a modal with the file's full path in the shared folder, ready to copy
 * into the file explorer (browsers cannot open \\server\share paths).
 */
export function SourceLink({ path, children }: { path: string; children: ReactNode }) {
	const [open, setOpen] = useState(false);
	const [copied, setCopied] = useState(false);
	const name = path.split(/[\\/]/).pop() || path;
	const folder = path.slice(0, Math.max(0, path.length - name.length)).replace(/[\\/]$/, "");

	const copy = async () => {
		try {
			await navigator.clipboard.writeText(path);
			setCopied(true);
			toast.success("Ruta copiada");
			setTimeout(() => setCopied(false), 2000);
		} catch {
			toast.error("No se pudo copiar la ruta");
		}
	};

	return (
		<>
			<button
				type="button"
				onClick={() => setOpen(true)}
				className="inline cursor-pointer text-left font-medium text-primary underline underline-offset-4 hover:opacity-80"
				title="Ver dónde está el documento"
			>
				{children}
			</button>
			<Dialog open={open} onOpenChange={setOpen}>
				<DialogContent className="max-w-2xl">
					<DialogHeader>
						<DialogTitle className="flex items-start gap-2 pr-6 leading-snug">
							<FileTextIcon className="mt-0.5 size-5 shrink-0 text-muted-foreground" />
							<span className="break-words">{name}</span>
						</DialogTitle>
						<DialogDescription>Ubicación del documento</DialogDescription>
					</DialogHeader>
					{folder && (
						<div className="space-y-1">
							<p className="text-xs font-medium text-muted-foreground">Carpeta</p>
							<p className="break-all rounded-md bg-muted px-3 py-2 font-mono text-xs">{folder}</p>
						</div>
					)}
					<div className="space-y-1">
						<p className="text-xs font-medium text-muted-foreground">Ruta completa</p>
						<p className="break-all rounded-md bg-muted px-3 py-2 font-mono text-xs">{path}</p>
					</div>
					<div className="flex justify-end">
						<button
							type="button"
							onClick={copy}
							className="inline-flex items-center gap-2 rounded-md border border-border px-3 py-1.5 text-sm hover:bg-muted"
						>
							{copied ? <CheckIcon className="size-4" /> : <CopyIcon className="size-4" />}
							Copiar ruta
						</button>
					</div>
					<p className="text-xs text-muted-foreground">
						Pega la ruta en la barra de direcciones del Explorador de archivos para abrir el
						documento.
					</p>
				</DialogContent>
			</Dialog>
		</>
	);
}
