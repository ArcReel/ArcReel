export type VoiceConsistencyTier = "native" | "soft" | "none";

export type VideoAudioControl = "controllable" | "always_on" | "always_off";

export type VideoRoute = "i2v" | "r2v";

export type BillingMode = "metered" | "subscription";

export type ImageInputMode = "default" | "url";

export type VideoExclusiveInputSlot =
  | "first_frame"
  | "last_frame"
  | "reference_images"
  | "reference_audio";
