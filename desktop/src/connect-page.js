// Asks for the machine to connect to: one of the user's SSH settings, or any other.

const { machines, connect } = window.makkerDesktop;
const [form, input, list] = ["form", "input", "datalist"].map((el) => document.querySelector(el));

form.addEventListener("submit", (event) => {
  event.preventDefault();
  connect(input.value.trim());
});
list.append(...(await machines()).map((name) => new Option(name)));
