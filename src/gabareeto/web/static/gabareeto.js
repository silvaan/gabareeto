// File pickers: show the chosen file name and highlight the drop area while dragging.
document.addEventListener("change", (event) => {
  const input = event.target;
  const zone = input.closest && input.closest(".dropzone");
  if (!zone) return;
  const file = input.files && input.files[0];
  zone.querySelector(".file-name").textContent = file ? file.name : zone.dataset.empty;
  zone.classList.toggle("has-file", Boolean(file));
});

for (const type of ["dragenter", "dragover"]) {
  document.addEventListener(type, (event) => {
    const zone = event.target.closest && event.target.closest(".dropzone");
    if (zone) zone.classList.add("dragging");
  });
}
for (const type of ["dragleave", "drop"]) {
  document.addEventListener(type, (event) => {
    const zone = event.target.closest && event.target.closest(".dropzone");
    if (zone) zone.classList.remove("dragging");
  });
}
