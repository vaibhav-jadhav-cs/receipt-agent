export const AWS_CONFIG = {
  apiUrl: (import.meta.env.VITE_API_URL || "").replace(/\/+$/, ""),
  userPoolId: import.meta.env.VITE_USER_POOL_ID || "",
  userPoolClientId: import.meta.env.VITE_USER_POOL_CLIENT_ID || "",
  region: import.meta.env.VITE_REGION || "us-east-1",
};

export function getMissingEnvVars() {
  const required = [
    ["VITE_API_URL", AWS_CONFIG.apiUrl],
    ["VITE_USER_POOL_ID", AWS_CONFIG.userPoolId],
    ["VITE_USER_POOL_CLIENT_ID", AWS_CONFIG.userPoolClientId],
    ["VITE_REGION", AWS_CONFIG.region],
  ];
  return required.filter(([, value]) => !value).map(([key]) => key);
}

export const amplifyConfig = {
  Auth: {
    Cognito: {
      userPoolId: AWS_CONFIG.userPoolId,
      userPoolClientId: AWS_CONFIG.userPoolClientId,
      loginWith: {
        email: true,
      },
    },
  },
};
