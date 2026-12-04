"use client";

import { AlertCircle, CheckCircle2, Clock, FolderSync, Network, Trash2 } from "lucide-react";
import { useParams } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { baseApiService } from "@/lib/apis/base-api.service";
import { getWorkspaceIdNumber } from "@/lib/route-params";
import { cn } from "@/lib/utils";

type EstadoCarpeta = "pendiente" | "sincronizando" | "al_dia" | "error";

interface CarpetaRed {
	ruta: string;
	nombre: string;
	agregada?: string | null;
	estado: EstadoCarpeta;
	mensaje?: string | null;
	archivos?: number | null;
	ultima_sincronizacion?: string | null;
}

const ESTADOS: Record<EstadoCarpeta, { texto: string; clase: string; Icono: typeof Clock }> = {
	pendiente: { texto: "En espera", clase: "text-muted-foreground", Icono: Clock },
	sincronizando: { texto: "Sincronizando…", clase: "text-sky-500", Icono: FolderSync },
	al_dia: { texto: "Al día", clase: "text-emerald-500", Icono: CheckCircle2 },
	error: { texto: "Con problemas", clase: "text-red-500", Icono: AlertCircle },
};

function mensajeDeError(error: unknown, porDefecto: string): string {
	return error instanceof Error && error.message ? error.message : porDefecto;
}

function fecha(valor?: string | null): string | null {
	if (!valor) return null;
	const d = new Date(valor);
	return Number.isNaN(d.getTime()) ? null : d.toLocaleString("es-CO");
}

/**
 * "Carpetas compartidas": the network folders this workspace keeps in sync.
 * Adding one only needs its address (\\servidor\carpeta\...); the sync
 * service picks it up within seconds. Removing one also removes its documents
 * from SurfSense (never the files on the server).
 */
export function CarpetasRedButton({ className }: { className?: string }) {
	const params = useParams();
	const workspaceId = getWorkspaceIdNumber(params);
	const [abierto, setAbierto] = useState(false);

	if (!workspaceId) return null;

	return (
		<>
			<Button
				type="button"
				variant="outline"
				size="sm"
				onClick={() => setAbierto(true)}
				className={cn(
					"h-8 min-w-0 basis-36 flex-1 gap-1.5 border-0 bg-white text-gray-700 shadow-none hover:bg-accent hover:text-accent-foreground dark:bg-white dark:text-gray-800",
					className
				)}
			>
				<Network size={13} />
				<span className="truncate">Carpetas compartidas</span>
			</Button>
			<CarpetasRedDialog workspaceId={workspaceId} open={abierto} onOpenChange={setAbierto} />
		</>
	);
}

function CarpetasRedDialog({
	workspaceId,
	open,
	onOpenChange,
}: {
	workspaceId: number;
	open: boolean;
	onOpenChange: (open: boolean) => void;
}) {
	const url = `/api/v1/workspaces/${workspaceId}/carpetas-red`;
	const [carpetas, setCarpetas] = useState<CarpetaRed[] | null>(null);
	const [ruta, setRuta] = useState("");
	const [error, setError] = useState<string | null>(null);
	const [guardando, setGuardando] = useState(false);
	const [porQuitar, setPorQuitar] = useState<CarpetaRed | null>(null);
	const [quitando, setQuitando] = useState(false);

	const cargar = useCallback(async () => {
		try {
			setCarpetas((await baseApiService.get<CarpetaRed[]>(url)) ?? []);
		} catch (e) {
			setCarpetas((actual) => actual ?? []);
			setError(mensajeDeError(e, "No se pudo leer la lista de carpetas."));
		}
	}, [url]);

	// Refresh while open: the sync service updates each folder's progress.
	useEffect(() => {
		if (!open) return;
		cargar();
		const intervalo = window.setInterval(cargar, 5000);
		return () => window.clearInterval(intervalo);
	}, [open, cargar]);

	const agregar = async (evento: FormEvent) => {
		evento.preventDefault();
		if (!ruta.trim() || guardando) return;
		setGuardando(true);
		setError(null);
		try {
			await baseApiService.post(url, undefined, { body: { ruta } });
			setRuta("");
			toast.success("Carpeta agregada. Empezará a sincronizarse en unos segundos.");
			await cargar();
		} catch (e) {
			setError(mensajeDeError(e, "No se pudo agregar la carpeta."));
		} finally {
			setGuardando(false);
		}
	};

	const quitar = async () => {
		if (!porQuitar) return;
		setQuitando(true);
		try {
			await baseApiService.delete(`${url}?ruta=${encodeURIComponent(porQuitar.ruta)}`);
			toast.success(`Se quitó «${porQuitar.nombre}» y se están borrando sus documentos.`);
			setPorQuitar(null);
			await cargar();
		} catch (e) {
			toast.error(mensajeDeError(e, "No se pudo quitar la carpeta."));
		} finally {
			setQuitando(false);
		}
	};

	return (
		<>
			<Dialog open={open} onOpenChange={onOpenChange}>
				<DialogContent className="sm:max-w-2xl">
					<DialogHeader>
						<DialogTitle>Carpetas compartidas</DialogTitle>
						<DialogDescription>
							Pega la dirección de una carpeta de la red. SurfSense lee sus documentos (PDF, Word,
							Excel y PowerPoint) y se mantiene al día solo cuando alguien agrega, cambia o borra
							archivos.
						</DialogDescription>
					</DialogHeader>

					<form onSubmit={agregar} className="flex flex-col gap-2 sm:flex-row">
						<Input
							value={ruta}
							onChange={(e) => {
								setRuta(e.target.value);
								setError(null);
							}}
							placeholder="\\160.1.1.230\Calidad\Manuales"
							aria-label="Dirección de la carpeta compartida"
							className="flex-1 font-mono text-sm"
							disabled={guardando}
						/>
						<Button type="submit" disabled={!ruta.trim() || guardando}>
							{guardando ? <Spinner size="xs" /> : null}
							Agregar
						</Button>
					</form>
					{error && <p className="text-sm text-red-500">{error}</p>}

					<div className="max-h-[50vh] space-y-2 overflow-y-auto">
						{carpetas === null ? (
							<div className="flex justify-center py-6">
								<Spinner size="sm" />
							</div>
						) : carpetas.length === 0 ? (
							<p className="py-6 text-center text-sm text-muted-foreground">
								Todavía no hay carpetas compartidas.
							</p>
						) : (
							carpetas.map((carpeta) => {
								const { texto, clase, Icono } = ESTADOS[carpeta.estado] ?? ESTADOS.pendiente;
								const ultima = fecha(carpeta.ultima_sincronizacion);
								return (
									<div key={carpeta.ruta} className="flex items-start gap-3 rounded-lg border p-3">
										<div className="min-w-0 flex-1 space-y-1">
											<p className="truncate font-medium text-sm">{carpeta.nombre}</p>
											<p className="break-all font-mono text-xs text-muted-foreground">
												{carpeta.ruta}
											</p>
											<p className={cn("flex items-center gap-1.5 text-xs", clase)}>
												<Icono
													className={cn(
														"h-3.5 w-3.5 shrink-0",
														carpeta.estado === "sincronizando" && "animate-pulse"
													)}
												/>
												{texto}
												{typeof carpeta.archivos === "number" && (
													<span className="text-muted-foreground">
														· {carpeta.archivos} archivo{carpeta.archivos === 1 ? "" : "s"}
													</span>
												)}
												{ultima && (
													<span className="text-muted-foreground">· última vez {ultima}</span>
												)}
											</p>
											{carpeta.mensaje && <p className="text-xs text-red-500">{carpeta.mensaje}</p>}
										</div>
										<Button
											type="button"
											variant="ghost"
											size="icon"
											className="h-8 w-8 shrink-0 text-muted-foreground hover:text-red-500"
											aria-label={`Quitar ${carpeta.nombre}`}
											onClick={() => setPorQuitar(carpeta)}
										>
											<Trash2 className="h-4 w-4" />
										</Button>
									</div>
								);
							})
						)}
					</div>
				</DialogContent>
			</Dialog>

			<AlertDialog open={porQuitar !== null} onOpenChange={(o) => !o && setPorQuitar(null)}>
				<AlertDialogContent>
					<AlertDialogHeader>
						<AlertDialogTitle>¿Quitar «{porQuitar?.nombre}»?</AlertDialogTitle>
						<AlertDialogDescription>
							Se dejará de sincronizar y sus documentos se borrarán de SurfSense, así que el chat ya
							no responderá con ellos. Los archivos en el servidor no se tocan.
						</AlertDialogDescription>
					</AlertDialogHeader>
					<AlertDialogFooter>
						<AlertDialogCancel disabled={quitando}>Cancelar</AlertDialogCancel>
						<AlertDialogAction
							onClick={(e) => {
								e.preventDefault();
								quitar();
							}}
							disabled={quitando}
							className="bg-red-600 text-white hover:bg-red-700"
						>
							{quitando ? "Quitando…" : "Quitar y borrar documentos"}
						</AlertDialogAction>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</>
	);
}
