"use client";

import { AlertCircle, CheckCircle2, Clock, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { type ReactNode, useMemo } from "react";
import type { DocumentNodeDoc } from "@/lib/documents/document-tree-types";
import { cn } from "@/lib/utils";

type StatusFilter = "all" | "ready" | "processing" | "failed";

interface IndexingStatusBarProps {
	documents: DocumentNodeDoc[];
	filter: StatusFilter;
	onFilterChange: (filter: StatusFilter) => void;
}

function docBucket(doc: DocumentNodeDoc): Exclude<StatusFilter, "all"> {
	const state = doc.status?.state ?? "ready";
	if (state === "failed") return "failed";
	if (state === "pending" || state === "processing") return "processing";
	return "ready";
}

export function IndexingStatusBar({ documents, filter, onFilterChange }: IndexingStatusBarProps) {
	const t = useTranslations("documents");
	const counts = useMemo(() => {
		let ready = 0;
		let processing = 0;
		let failed = 0;
		for (const doc of documents) {
			const bucket = docBucket(doc);
			if (bucket === "ready") ready += 1;
			else if (bucket === "processing") processing += 1;
			else failed += 1;
		}
		return { ready, processing, failed, total: documents.length };
	}, [documents]);

	if (counts.total === 0) return null;

	const chips: {
		id: StatusFilter;
		label: string;
		count: number;
		icon: ReactNode;
		activeClass: string;
	}[] = [
		{
			id: "all",
			label: t("status_all"),
			count: counts.total,
			icon: null,
			activeClass: "border-primary bg-primary/10 text-foreground",
		},
		{
			id: "ready",
			label: t("status_indexed"),
			count: counts.ready,
			icon: <CheckCircle2 className="h-3 w-3 text-emerald-600 dark:text-emerald-400" />,
			activeClass: "border-emerald-500/50 bg-emerald-500/10 text-foreground",
		},
		{
			id: "processing",
			label: t("status_indexing"),
			count: counts.processing,
			icon:
				counts.processing > 0 ? (
					<Loader2 className="h-3 w-3 animate-spin text-primary" />
				) : (
					<Clock className="h-3 w-3 text-muted-foreground" />
				),
			activeClass: "border-primary/50 bg-primary/10 text-foreground",
		},
		{
			id: "failed",
			label: t("status_failed"),
			count: counts.failed,
			icon: <AlertCircle className="h-3 w-3 text-destructive" />,
			activeClass: "border-destructive/50 bg-destructive/10 text-foreground",
		},
	];

	return (
		<div
			className="flex flex-wrap items-center gap-1.5 border-b border-border/60 px-2 py-1.5"
			role="toolbar"
			aria-label={t("status_toolbar_aria")}
		>
			{chips.map((chip) => {
				if (chip.id !== "all" && chip.count === 0 && filter !== chip.id) return null;
				const active = filter === chip.id;
				return (
					<button
						key={chip.id}
						type="button"
						onClick={() => onFilterChange(chip.id)}
						className={cn(
							"inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors",
							active
								? chip.activeClass
								: "border-transparent bg-muted/40 text-muted-foreground hover:bg-muted"
						)}
						aria-pressed={active}
					>
						{chip.icon}
						<span>
							{chip.label} · {chip.count}
						</span>
					</button>
				);
			})}
		</div>
	);
}

export type { StatusFilter };
export { docBucket };
