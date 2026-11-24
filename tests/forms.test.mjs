import assert from "node:assert/strict";
import { test } from "node:test";
import { bindForm } from "../static/forms.mjs";

function fixture(valid = true) {
  const attributes = new Map();
  const controls = [{ disabled: false }, { disabled: true }];
  const classes = new Set();
  const form = {
    classList: { add: (name) => classes.add(name) },
    addEventListener() {},
    reportValidity: () => valid,
    querySelectorAll: () => controls,
    getAttribute: (name) => attributes.get(name) ?? null,
    setAttribute: (name, value) => attributes.set(name, value),
    removeAttribute: (name) => attributes.delete(name),
  };
  return { form, controls, classes };
}
const event = () => ({ preventDefault() {} });

test("invalid form never submits and enables Bootstrap validation feedback", async () => {
  const { form, controls, classes } = fixture(false);
  let calls = 0;
  const listener = bindForm(form, { submit: () => { calls++; } });
  await listener(event());
  assert.equal(calls, 0);
  assert.ok(classes.has("was-validated"));
  assert.equal(controls[0].disabled, false);
});

test("duplicate submissions are blocked and original control state is restored", async () => {
  const { form, controls } = fixture();
  let resolve;
  let calls = 0;
  const listener = bindForm(form, { submit: () => { calls++; return new Promise((done) => { resolve = done; }); } });
  const first = listener(event());
  assert.equal(form.getAttribute("aria-busy"), "true");
  assert.ok(controls.every((control) => control.disabled));
  await listener(event());
  assert.equal(calls, 1);
  resolve();
  await first;
  assert.equal(form.getAttribute("aria-busy"), null);
  assert.deepEqual(controls.map((control) => control.disabled), [false, true]);
});

test("failed submission shows the error and remains retryable", async () => {
  const { form, controls } = fixture();
  form.setAttribute("aria-busy", "false");
  let errors = [];
  let calls = 0;
  const listener = bindForm(form, {
    submit: async () => { calls++; throw new Error("Please try again"); },
    onError: (error) => errors.push(error.message),
  });
  await listener(event());
  await listener(event());
  assert.equal(calls, 2);
  assert.deepEqual(errors, ["Please try again", "Please try again"]);
  assert.equal(controls[0].disabled, false);
  assert.equal(form.getAttribute("aria-busy"), "false");
});

test("an asynchronous error handler finishes before retry is enabled", async () => {
  const { form, controls } = fixture();
  let finish;
  let errors = 0;
  const listener = bindForm(form, {
    submit: () => { throw new Error("Unavailable"); },
    onError: () => { errors++; return new Promise(resolve => { finish = resolve; }); },
  });
  const request = listener(event());
  assert.equal(form.getAttribute("aria-busy"), "true");
  await listener(event());
  assert.equal(errors, 1);
  assert.equal(controls[0].disabled, true);
  finish();
  await request;
  assert.equal(controls[0].disabled, false);
});

test("a missing error callback propagates the failure and still restores the form", async () => {
  const { form, controls } = fixture();
  const listener = bindForm(form, { submit: () => { throw new Error("Unavailable"); } });
  await assert.rejects(listener(event()), /Unavailable/);
  assert.equal(form.getAttribute("aria-busy"), null);
  assert.equal(controls[0].disabled, false);
});
