// PDFs are shown by the app's own pdf.js viewer (web/src/reader/PdfView.tsx), not through foliate-js.
// This stub replaces foliate-js's pdf.js adapter so its 13 MB pdf.js copy is not bundled.
export const makePDF = async () => { throw new Error('PDF is opened by the PDF viewer, not foliate-js') }
