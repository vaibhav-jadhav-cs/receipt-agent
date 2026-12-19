import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Amplify } from "aws-amplify";
import { amplifyConfig, getMissingEnvVars } from "./aws-config";
import App from "./App.jsx";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/components.css";

const missingVars = getMissingEnvVars();
if (missingVars.length === 0) {
  Amplify.configure(amplifyConfig);
} else {
  console.warn(
    `Missing Vite environment variables: ${missingVars.join(", ")}. Copy .env.example to frontend/.env and populate from CloudFormation outputs.`
  );
}

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <App />
  </StrictMode>
);
