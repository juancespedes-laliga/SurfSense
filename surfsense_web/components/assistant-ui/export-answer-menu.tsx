"use client";

import { useAuiState } from "@assistant-ui/react";
import { DownloadIcon, FileSpreadsheet, FileText, Printer } from "lucide-react";
import { type FC, useState } from "react";
import { toast } from "sonner";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { baseApiService, ResponseType } from "@/lib/apis/base-api.service";

type Formato = "docx" | "pdf" | "xlsx";

const ETIQUETAS: Record<Formato, string> = {
	docx: "Word",
	pdf: "PDF",
	xlsx: "Excel",
};

/** Which file the user asked for in their question ("hazme un Word con ..."), if any. */
export function formatoPedido(pregunta: string): Formato | null {
	const texto = pregunta.toLowerCase();
	if (/\b(word|docx?)\b/.test(texto)) return "docx";
	if (/\b(excel|xlsx?|hoja de c[aá]lculo)\b/.test(texto)) return "xlsx";
	if (/\bpdf\b/.test(texto)) return "pdf";
	return null;
}

function tituloArchivo(pregunta: string): string {
	const limpio = pregunta.replace(/@\S+/g, "").replace(/\s+/g, " ").trim().slice(0, 80);
	return limpio || "Respuesta";
}

async function pedirArchivo(markdown: string, formato: "docx" | "xlsx" | "html", titulo: string) {
	return baseApiService.request("/api/v1/exportar", undefined, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: { markdown, formato, titulo },
		responseType: ResponseType.BLOB,
	});
}

function guardar(blob: Blob, nombre: string) {
	const url = URL.createObjectURL(blob);
	const enlace = document.createElement("a");
	enlace.href = url;
	enlace.download = nombre;
	enlace.click();
	window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * Download a chat answer as Word, Excel or PDF. The backend builds the file
 * (images and tables included); PDF opens the browser's print dialog, where
 * "Guardar como PDF" saves it.
 */
export const ExportAnswerMenu: FC<{ answerText: string }> = ({ answerText }) => {
	const [ocupado, setOcupado] = useState<Formato | null>(null);
	const messageId = useAuiState(({ message }) => message?.id);
	// The user question this answer replies to: the closest user message before it.
	const pregunta = useAuiState(({ thread }) => {
		const mensajes = thread.messages;
		const indice = mensajes.findIndex((m) => m.id === messageId);
		for (let i = (indice === -1 ? mensajes.length : indice) - 1; i >= 0; i--) {
			const mensaje = mensajes[i];
			if (mensaje.role !== "user") continue;
			return (Array.isArray(mensaje.content) ? mensaje.content : [])
				.map((parte) => (parte.type === "text" ? parte.text : ""))
				.join(" ");
		}
		return "";
	});
	const pedido = formatoPedido(pregunta);
	const titulo = tituloArchivo(pregunta);

	const descargar = async (formato: Formato) => {
		if (!answerText || ocupado) return;
		setOcupado(formato);
		// Opened right away, inside the click, so the browser does not block it.
		const ventana = formato === "pdf" ? window.open("", "_blank") : null;
		try {
			if (formato === "pdf") {
				if (!ventana) throw new Error("popup");
				ventana.document.write("<p style='font-family:sans-serif'>Preparando el PDF…</p>");
				const blob = await pedirArchivo(answerText, "html", titulo);
				const html = await blob.text();
				ventana.document.open();
				ventana.document.write(html);
				ventana.document.close();
				// Print once: on load, or after a moment where load does not fire
				// after document.write.
				let impreso = false;
				const imprimir = () => {
					if (impreso || ventana.closed) return;
					impreso = true;
					ventana.focus();
					ventana.print();
				};
				ventana.addEventListener("load", imprimir, { once: true });
				window.setTimeout(imprimir, 800);
			} else {
				const blob = await pedirArchivo(answerText, formato, titulo);
				guardar(blob, `${titulo.replace(/[\\/:*?"<>|]+/g, " ").trim() || "respuesta"}.${formato}`);
			}
		} catch (error) {
			ventana?.close();
			toast.error(
				error instanceof Error && error.message === "popup"
					? "El navegador bloqueó la ventana del PDF. Permite las ventanas emergentes para este sitio."
					: `No se pudo crear el archivo ${ETIQUETAS[formato]}.`
			);
		} finally {
			setOcupado(null);
		}
	};

	const icono = (formato: Formato) =>
		formato === "xlsx" ? (
			<FileSpreadsheet className="h-4 w-4" />
		) : formato === "pdf" ? (
			<Printer className="h-4 w-4" />
		) : (
			<FileText className="h-4 w-4" />
		);

	return (
		<>
			{pedido && (
				<Button
					type="button"
					size="sm"
					variant="secondary"
					className="h-7 gap-1.5 px-2 text-xs"
					disabled={!answerText || ocupado !== null}
					onClick={() => descargar(pedido)}
				>
					{icono(pedido)}
					{ocupado === pedido ? "Creando…" : `Descargar ${ETIQUETAS[pedido]}`}
				</Button>
			)}
			<DropdownMenu>
				<DropdownMenuTrigger asChild>
					<TooltipIconButton
						tooltip="Descargar como Word, PDF o Excel"
						disabled={!answerText || ocupado !== null}
					>
						<DownloadIcon />
					</TooltipIconButton>
				</DropdownMenuTrigger>
				<DropdownMenuContent align="start">
					{(Object.keys(ETIQUETAS) as Formato[]).map((formato) => (
						<DropdownMenuItem key={formato} onSelect={() => descargar(formato)}>
							{icono(formato)}
							{ETIQUETAS[formato]}
						</DropdownMenuItem>
					))}
				</DropdownMenuContent>
			</DropdownMenu>
		</>
	);
};
