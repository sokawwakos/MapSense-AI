import type { SensoryPerception, SensoryRehearsal } from "./types";

// Only mounted exploration owns the simulated observer. Clear it on unmount.
export const guide: {
  observer?: SensoryPerception;
  selection?: {map:string; room:string};
  preview?: {map:string; target:string; result:SensoryRehearsal};
} = {};
