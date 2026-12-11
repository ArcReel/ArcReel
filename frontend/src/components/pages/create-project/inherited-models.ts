import type { ModelConfigValue } from "@/components/shared/model-config/ModelConfigSection";

export const INHERITED_MODELS: ModelConfigValue = {
  videoBackend: "",
  videoProviderI2V: "",
  videoProviderR2V: "",
  imageBackendDefault: "",
  imageBackendT2I: "",
  imageBackendI2I: "",
  textBackendDefault: "",
  textBackendSimple: "",
  textBackendComplex: "",
  textReasoningEffortSimple: "",
  textReasoningEffortComplex: "",
  defaultDuration: null,
  videoResolution: null,
  imageResolution: null,
  imageResolutions: {},
  imageQuality: null,
};

export function modelsInherited(models: ModelConfigValue): boolean {
  return (Object.keys(INHERITED_MODELS) as (keyof ModelConfigValue)[]).every(
    (key) => JSON.stringify(models[key] ?? null) === JSON.stringify(INHERITED_MODELS[key] ?? null),
  );
}
