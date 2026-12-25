const CREDENTIAL_OPTIONS = ["--source-token-env", "--target-api-key-env"] as const;
type CredentialOption = (typeof CREDENTIAL_OPTIONS)[number];
export type CredentialVariables = Partial<Record<CredentialOption, string>>;

export function isCredentialOption(token: string): token is CredentialOption {
  return CREDENTIAL_OPTIONS.some((option) => option === token);
}

export function readCredentials(variables: CredentialVariables): { sourceToken?: string; targetApiKey?: string } {
  return {
    sourceToken: readCredential(variables, "--source-token-env"),
    targetApiKey: readCredential(variables, "--target-api-key-env"),
  };
}

function readCredential(variables: CredentialVariables, optionName: CredentialOption): string | undefined {
  const variableName = variables[optionName];
  if (variableName === undefined) {
    return undefined;
  }
  const credential = process.env[variableName]?.trim();
  if (!credential) {
    throw new Error(`${optionName} must name an environment variable that is set and not empty.`);
  }
  return credential;
}
