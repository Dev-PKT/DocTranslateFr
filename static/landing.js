const btnSplit = document.getElementById("btnShowSplit");
const btnFr = document.getElementById("btnShowFr");
const demoBody = document.getElementById("demoBody");

if (btnSplit && btnFr && demoBody) {
  btnSplit.addEventListener("click", () => {
    btnSplit.classList.add("active");
    btnFr.classList.remove("active");
    demoBody.classList.remove("fr-only");
  });
  btnFr.addEventListener("click", () => {
    btnFr.classList.add("active");
    btnSplit.classList.remove("active");
    demoBody.classList.add("fr-only");
  });
}
