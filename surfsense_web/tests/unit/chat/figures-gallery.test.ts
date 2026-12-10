import assert from "node:assert/strict";
import test from "node:test";
import { groupFigureRuns, placeFiguresNearCitations } from "@/lib/figures";

const fig = (n: number, title?: string) =>
	`![Figura](/api/v1/figuras/${String(n).repeat(64).slice(0, 64)}.png${title ? ` "${title}"` : ""})`;

test("consecutive figures become one paragraph", () => {
	const md = `Texto.\n\n${fig(1)}\n\n${fig(2)}\n\n${fig(3)}\n\nMás texto.`;
	assert.equal(groupFigureRuns(md), `Texto.\n\n${fig(1)}\n${fig(2)}\n${fig(3)}\n\nMás texto.`);
});

test("figures separated by text stay apart", () => {
	const md = `${fig(1)}\n\nUn párrafo.\n\n${fig(2)}`;
	assert.equal(groupFigureRuns(md), md);
});

test("figures inside a code fence are left alone", () => {
	const md = `\`\`\`\n${fig(1)}\n\n${fig(2)}\n\`\`\``;
	assert.equal(groupFigureRuns(md), md);
});

test("tagged figures of the same block share one gallery under it", () => {
	const md = [
		"- Líder: Médico [citation:10]",
		"",
		"Otro párrafo [citation:20]",
		"",
		fig(1, "cita:10"),
		"",
		fig(2, "cita:10"),
	].join("\n");
	assert.equal(
		placeFiguresNearCitations(md),
		[
			"- Líder: Médico [citation:10]",
			"",
			`${fig(1, "cita:10")}\n${fig(2, "cita:10")}`,
			"",
			"Otro párrafo [citation:20]",
		].join("\n")
	);
});

test("related figures after a label form one gallery", () => {
	const md = `**Imágenes relacionadas** · _nota_\n\n${fig(4)}\n${fig(5)}`;
	assert.equal(placeFiguresNearCitations(md), md);
});
