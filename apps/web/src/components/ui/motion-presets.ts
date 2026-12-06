import type { Transition } from "motion/react";

export const APPLE_SPRING_DEFAULT: Transition = {
  type: "spring",
  visualDuration: 0.35,
  bounce: 0,
};

export const APPLE_SPRING_SNAPPY: Transition = {
  type: "spring",
  visualDuration: 0.24,
  bounce: 0,
};

export const APPLE_SPRING_MOMENTUM: Transition = {
  type: "spring",
  visualDuration: 0.38,
  bounce: 0.18,
};

export const APPLE_TAP_SCALE = { scale: 0.97 };

export function projectMomentum(initialVelocityPxPerSec: number, decelerationRate = 0.998): number {
  return (initialVelocityPxPerSec / 1000) * (decelerationRate / (1 - decelerationRate));
}

export function rubberband(overshoot: number, dimension: number, constant = 0.55): number {
  return (overshoot * dimension * constant) / (dimension + constant * Math.abs(overshoot));
}
