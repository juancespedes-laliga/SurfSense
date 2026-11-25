// ponytail: was Instrument_Sans via next/font/google; that fetch breaks Docker
// builds on this network. System stack keeps .style.fontFamily for docs layout.
export const siteSansFont = {
	className: "font-sans",
	variable: "",
	style: {
		fontFamily: 'ui-sans-serif, system-ui, "Segoe UI", Roboto, sans-serif',
	},
};
