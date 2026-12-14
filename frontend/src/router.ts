// URLs: /<ansicht> and /<ansicht>/<posting id>, so a reload keeps the view and the selected posting.
// IDs contain ":" and "/" (e.g. mail:https://…); the router encodes them into one path segment.
import { createRouter, createWebHistory } from "vue-router";
import StelleView from "./components/StelleView.vue";
import Kosten from "./components/Kosten.vue";

export const ANSICHTEN = ["offen", "bewerben", "ohne_grund", "aussortiert"] as const;

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/offen" },
    { path: `/:ansicht(${ANSICHTEN.join("|")})/:id?`, name: "stelle", component: StelleView },
    { path: "/kosten", name: "kosten", component: Kosten },
    { path: "/:rest(.*)*", redirect: "/offen" },
  ],
});
