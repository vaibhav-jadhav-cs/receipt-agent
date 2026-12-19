# IAM Least-Privilege Audit

Generated automatically by `scripts/iam_audit.py` from `template.yaml`.

- **Total policy statements audited:** 140
- **Policy violations:** 0
- **Approved `Resource: "*"` exceptions (AWS service limitations):**
  1. `ExtractTextractFunction` (`AllowTextractAnalyzeExpense`): `textract:AnalyzeExpense` does not support resource-level ARN scoping.
  2. `ProcessReceiptStateMachineRole` (`AllowStepFunctionsCloudWatchLoggingAndXRay`): CloudWatch Logs Delivery and X-Ray telemetry require `"*"`.

| Resource | Sid | Actions | Scoped Target(s) |
|---|---|---|---|
| `AnalyticsApiFunction` | `AllowReadExpensesAnalytics` | `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:BatchGetItem` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `BudgetsApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `BudgetsApiFunction` | `AllowManageUserBudgets` | `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem` | `!GetAtt:BudgetsTable.Arn` |
| `BudgetsApiFunction` | `AllowReadSeedCategoriesForBudgetValidation` | `dynamodb:Query`, `dynamodb:PutItem` | `!GetAtt:CategoriesTable.Arn` |
| `BudgetsApiFunction` | `AllowReadExpensesByDateForBudgetStatus` | `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `CategoriesApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `CategoriesApiFunction` | `AllowManageUserCategories` | `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:DeleteItem` | `!GetAtt:CategoriesTable.Arn` |
| `CategoriesApiFunction` | `AllowManageUserRules` | `dynamodb:Query`, `dynamodb:DeleteItem` | `!GetAtt:CorrectionsTable.Arn` |
| `CategoriesApiFunction` | `AllowCheckAndReassignExpensesCategory` | `dynamodb:Query`, `dynamodb:UpdateItem` | `!GetAtt:ExpensesTable.Arn` |
| `CategorizeAgentFunction` | `AllowReadSeedUserCategories` | `dynamodb:Query`, `dynamodb:PutItem` | `!GetAtt:CategoriesTable.Arn` |
| `CategorizeAgentFunction` | `AllowLookupAndIncrementCorrectionRules` | `dynamodb:Query`, `dynamodb:UpdateItem` | `!GetAtt:CorrectionsTable.Arn` |
| `CategorizeAgentFunction` | `AllowLookupVendorHistory` | `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByVendorKey` |
| `CategorizeAgentFunction` | `AllowIncrementAgentDailyCounter` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `CategorizeAgentFunction` | `AllowInvokeCategorizerModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${CategorizerModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${CategorizerModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `CategorizeAgentFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `ChatAgentFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `ChatAgentFunction` | `AllowReadExpensesOnly` | `dynamodb:Query`, `dynamodb:GetItem` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate; !Sub:${ExpensesTable.Arn}/index/ByVendorKey; !Sub:${ExpensesTable.Arn}/index/ByDupHash` |
| `ChatAgentFunction` | `AllowWriteExpenseDraftsOnly` | `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:PutItem` | `!GetAtt:ExpenseDraftsTable.Arn` |
| `ChatAgentFunction` | `AllowReadAndEnsureCategories` | `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:PutItem` | `!GetAtt:CategoriesTable.Arn` |
| `ChatAgentFunction` | `AllowReadSupportingTables` | `dynamodb:Query`, `dynamodb:GetItem` | `!GetAtt:BudgetsTable.Arn; !GetAtt:WarrantyItemsTable.Arn; !GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn` |
| `ChatAgentFunction` | `AllowManageChatSessions` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem` | `!GetAtt:ChatSessionsTable.Arn` |
| `ChatAgentFunction` | `AllowIncrementChatDailyCounter` | `dynamodb:GetItem`, `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `ChatAgentFunction` | `AllowInvokeChatModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `ChatAgentFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `ComputeInsightsFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `ComputeInsightsFunction` | `AllowReadExpensesForInsights` | `dynamodb:Query`, `dynamodb:Scan` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `ComputeInsightsFunction` | `AllowReadBudgetsForInsights` | `dynamodb:Query` | `!GetAtt:BudgetsTable.Arn` |
| `ComputeInsightsFunction` | `AllowReadWriteInsights` | `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:InsightsTable.Arn` |
| `ComputeInsightsFunction` | `AllowRateLimitInsightsRefresh` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `ComputeInsightsFunction` | `AllowReadPriceMemoryForInsights` | `dynamodb:Query` | `!GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn` |
| `ComputeInsightsFunction` | `AllowManageSubscriptionsForInsights` | `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:SubscriptionsTable.Arn` |
| `CreateWarrantyItemsFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `CreateWarrantyItemsFunction` | `AllowPutWarrantyItemsOnly` | `dynamodb:PutItem` | `!GetAtt:WarrantyItemsTable.Arn` |
| `CreateWarrantyItemsFunction` | `AllowReadUploadedOriginalProof` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/uploads/*` |
| `CreateWarrantyItemsFunction` | `AllowWriteVaultEnhancedCopy` | `s3:PutObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/vault/*` |
| `DailyRemindersFunction` | `AllowSweepWarrantyByExpiryAndUpdateStatus` | `dynamodb:Query`, `dynamodb:UpdateItem` | `!GetAtt:WarrantyItemsTable.Arn; !Sub:${WarrantyItemsTable.Arn}/index/ByExpiry` |
| `DailyRemindersFunction` | `AllowReadWriteAndTrackNotifiedInsights` | `dynamodb:Query`, `dynamodb:UpdateItem` | `!GetAtt:InsightsTable.Arn` |
| `DailyRemindersFunction` | `AllowReadScanAndAuditUserPrefs` | `dynamodb:GetItem`, `dynamodb:Scan`, `dynamodb:UpdateItem` | `!GetAtt:UserPrefsTable.Arn` |
| `DailyRemindersFunction` | `AllowEnforceOneDigestPerUserPerDay` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `DailyRemindersFunction` | `AllowQueryExpensesForOverdueRefunds` | `dynamodb:Query`, `dynamodb:Scan` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `DraftsApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `DraftsApiFunction` | `AllowManageExpenseDrafts` | `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem` | `!GetAtt:ExpenseDraftsTable.Arn` |
| `DraftsApiFunction` | `AllowCreateConfirmedExpense` | `dynamodb:GetItem`, `dynamodb:PutItem` | `!GetAtt:ExpensesTable.Arn` |
| `DraftsApiFunction` | `AllowCheckDuplicateHashes` | `dynamodb:Query` | `!Sub:${ExpensesTable.Arn}/index/ByDupHash` |
| `DraftsApiFunction` | `AllowReadAndEnsureCategoriesForDrafts` | `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:PutItem` | `!GetAtt:CategoriesTable.Arn` |
| `DraftsApiFunction` | `AllowApplyLearnedVendorRulesOnConfirm` | `dynamodb:Query`, `dynamodb:UpdateItem` | `!GetAtt:CorrectionsTable.Arn` |
| `EnrichFunction` | `AllowReadProcessedTextractJson` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/processed/*` |
| `EnrichFunction` | `AllowIncrementWarrantyLlmDailyCounter` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `EnrichFunction` | `AllowInvokeWarrantyClassificationModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${CategorizerModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${CategorizerModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `EnrichFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `ExportFunction` | `AllowReadExpensesForExport` | `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:BatchGetItem` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `ExportFunction` | `AllowWriteAndPresignExportsPrefixOnly` | `s3:PutObject`, `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/exports/*` |
| `ExtractBedrockVisionFunction` | `AllowReadUploadedReceipts` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/uploads/*` |
| `ExtractBedrockVisionFunction` | `AllowIncrementUserDailyCapCounter` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `ExtractBedrockVisionFunction` | `AllowInvokeConfiguredBedrockModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${BedrockModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${BedrockModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `ExtractBedrockVisionFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `ExtractTextractFunction` | `AllowReadUploadedAndPreprocessedReceipts` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/uploads/*; !Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/processed/*` |
| `ExtractTextractFunction` | `AllowWriteProcessedOutputs` | `s3:PutObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/processed/*` |
| `ExtractTextractFunction` | `AllowTextractAnalyzeExpense` | `textract:AnalyzeExpense` | `*` |
| `GetReceiptFunction` | `AllowGetReceiptAndExpense` | `dynamodb:GetItem` | `!GetAtt:ReceiptsTable.Arn; !GetAtt:ExpensesTable.Arn` |
| `GetReceiptFunction` | `AllowReadOriginalUpload` | `s3:GetObject` | `!Sub:${ReceiptsBucket.Arn}/uploads/*` |
| `JobsApiFunction` | `AllowManageExportJobs` | `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:ExportJobsTable.Arn` |
| `JobsApiFunction` | `AllowManageUserDeletionFlag` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:UserPrefsTable.Arn` |
| `JobsApiFunction` | `AllowCountExpensesForPack` | `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `JobsApiFunction` | `AllowIncrementPackAndDataExportDailyCounters` | `dynamodb:GetItem`, `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `JobsApiFunction` | `AllowPresignJobArchivesOnly` | `s3:GetObject` | `!Sub:${ReceiptsBucket.Arn}/exports/*` |
| `JobsApiFunction` | `AllowInvokeJobsWorkerAsync` | `lambda:InvokeFunction` | `!GetAtt:JobsWorkerFunction.Arn` |
| `JobsWorkerFunction` | `AllowManageExportJobsStatusAndCleanup` | `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:UpdateItem`, `dynamodb:BatchWriteItem`, `dynamodb:DeleteItem` | `!GetAtt:ExportJobsTable.Arn` |
| `JobsWorkerFunction` | `AllowReadExportAndDeleteUserTables` | `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:BatchGetItem`, `dynamodb:BatchWriteItem`, `dynamodb:DeleteItem` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate; !GetAtt:ReceiptsTable.Arn; !GetAtt:CategoriesTable.Arn; !GetAtt:CorrectionsTable.Arn; !GetAtt:UsageCountersTable.Arn; !GetAtt:ChatSessionsTable.Arn; !GetAtt:InsightsTable.Arn; !GetAtt:BudgetsTable.Arn; !GetAtt:UserPrefsTable.Arn; !GetAtt:WarrantyItemsTable.Arn; !GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn; !GetAtt:MonthlySummariesTable.Arn; !GetAtt:ReceiptHashesTable.Arn; !GetAtt:ExpenseDraftsTable.Arn; !GetAtt:SubscriptionsTable.Arn` |
| `JobsWorkerFunction` | `AllowReadOriginalReceiptsOnly` | `s3:GetObject` | `!Sub:${ReceiptsBucket.Arn}/uploads/*` |
| `JobsWorkerFunction` | `AllowWriteJobArchivesOnly` | `s3:PutObject`, `s3:PutObjectTagging` | `!Sub:${ReceiptsBucket.Arn}/exports/*` |
| `JobsWorkerFunction` | `AllowListUserPrefixesForAccountDeletion` | `s3:ListBucket`, `s3:ListBucketVersions` | `!GetAtt:ReceiptsBucket.Arn` |
| `JobsWorkerFunction` | `AllowDeleteUserS3ObjectsAndVersions` | `s3:DeleteObject`, `s3:DeleteObjectVersion` | `!Sub:${ReceiptsBucket.Arn}/uploads/*; !Sub:${ReceiptsBucket.Arn}/processed/*; !Sub:${ReceiptsBucket.Arn}/vault/*; !Sub:${ReceiptsBucket.Arn}/exports/*` |
| `JobsWorkerFunction` | `AllowGlobalSignOutAndDeleteCognitoUser` | `cognito-idp:AdminUserGlobalSignOut`, `cognito-idp:AdminDeleteUser` | `!GetAtt:CognitoUserPool.Arn` |
| `ListExpensesFunction` | `AllowQueryUserExpenses` | `dynamodb:Query`, `dynamodb:GetItem`, `dynamodb:BatchGetItem` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `ListReceiptsFunction` | `AllowQueryAndBatchGetUserReceipts` | `dynamodb:Query`, `dynamodb:BatchGetItem` | `!GetAtt:ReceiptsTable.Arn` |
| `ListReceiptsFunction` | `AllowBatchGetUserExpenseStatus` | `dynamodb:BatchGetItem` | `!GetAtt:ExpensesTable.Arn` |
| `MarkFailedFunction` | `AllowUpdateReceiptFailedStatus` | `dynamodb:UpdateItem` | `!GetAtt:ReceiptsTable.Arn` |
| `MarkUploadedFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `MarkUploadedFunction` | `AllowUpdateReceiptStatus` | `dynamodb:UpdateItem` | `!GetAtt:ReceiptsTable.Arn` |
| `MarkUploadedFunction` | `AllowStartProcessReceiptExecution` | `states:StartExecution` | `!Ref:ProcessReceiptStateMachine` |
| `MonthlySummaryApiFunction` | `AllowQueryExpensesForMonthlyReportApi` | `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `MonthlySummaryApiFunction` | `AllowManageMonthlySummaries` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:Query` | `!GetAtt:MonthlySummariesTable.Arn` |
| `MonthlySummaryApiFunction` | `AllowReadWriteOwnUserPrefs` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:UserPrefsTable.Arn` |
| `MonthlySummaryApiFunction` | `AllowReadSupportingTablesForSummary` | `dynamodb:Query` | `!GetAtt:BudgetsTable.Arn; !GetAtt:WarrantyItemsTable.Arn; !GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn; !GetAtt:InsightsTable.Arn` |
| `MonthlySummaryApiFunction` | `AllowRateLimitOnDemandMonthlySend` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `MonthlySummaryApiFunction` | `AllowInvokeNarrativeModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `MonthlySummaryApiFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `MonthlySummaryFunction` | `AllowQueryAndScanExpensesForMonthlySummary` | `dynamodb:Query`, `dynamodb:Scan` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `MonthlySummaryFunction` | `AllowManageMonthlySummaries` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:Query` | `!GetAtt:MonthlySummariesTable.Arn` |
| `MonthlySummaryFunction` | `AllowReadScanAndUpdateUserPrefs` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:Scan` | `!GetAtt:UserPrefsTable.Arn` |
| `MonthlySummaryFunction` | `AllowReadSupportingTablesForSummary` | `dynamodb:Query` | `!GetAtt:BudgetsTable.Arn; !GetAtt:WarrantyItemsTable.Arn; !GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn; !GetAtt:InsightsTable.Arn` |
| `MonthlySummaryFunction` | `AllowRateLimitOnDemandMonthlySend` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `MonthlySummaryFunction` | `AllowInvokeNarrativeModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `MonthlySummaryFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `PreprocessFunction` | `AllowReadOriginalUploadOnly` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/uploads/*` |
| `PreprocessFunction` | `AllowWritePreprocessedUnderProcessedPrefixOnly` | `s3:PutObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/processed/*` |
| `PreprocessFunction` | `AllowRecordPreprocessMetadata` | `dynamodb:UpdateItem` | `!GetAtt:ReceiptsTable.Arn` |
| `PresignUploadFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `PresignUploadFunction` | `AllowPutReceiptUploadsOnly` | `s3:PutObject` | `!Sub:${ReceiptsBucket.Arn}/uploads/*` |
| `PresignUploadFunction` | `AllowCreateReceiptRecord` | `dynamodb:PutItem` | `!GetAtt:ReceiptsTable.Arn` |
| `PresignUploadFunction` | `AllowClaimAndLookupReceiptHashes` | `dynamodb:PutItem`, `dynamodb:GetItem` | `!GetAtt:ReceiptHashesTable.Arn` |
| `PresignUploadFunction` | `AllowRateAndDailyUploadCounters` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `PricesApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `PricesApiFunction` | `AllowManageOwnPriceWatchData` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem`, `dynamodb:Query`, `dynamodb:BatchWriteItem` | `!GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn; !Sub:${PriceObservationsTable.Arn}/index/ByExpenseId` |
| `ProcessReceiptStateMachineRole` | `AllowInvokePipelineLambdas` | `lambda:InvokeFunction` | `!GetAtt:PreprocessFunction.Arn; !GetAtt:ExtractTextractFunction.Arn; !GetAtt:ExtractBedrockVisionFunction.Arn; !GetAtt:MergeResultsFunction.Arn; !GetAtt:ValidateFunction.Arn; !GetAtt:CategorizeAgentFunction.Arn; !GetAtt:EnrichFunction.Arn; !GetAtt:SaveExpenseFunction.Arn; !GetAtt:CreateWarrantyItemsFunction.Arn; !GetAtt:RecordPricesFunction.Arn; !GetAtt:MarkFailedFunction.Arn` |
| `ProcessReceiptStateMachineRole` | `AllowUpdateReceiptsTable` | `dynamodb:UpdateItem` | `!GetAtt:ReceiptsTable.Arn` |
| `ProcessReceiptStateMachineRole` | `AllowStepFunctionsCloudWatchLoggingAndXRay` | `logs:CreateLogDelivery`, `logs:GetLogDelivery`, `logs:UpdateLogDelivery`, `logs:DeleteLogDelivery`, `logs:ListLogDeliveries`, `logs:PutResourcePolicy`, `logs:DescribeResourcePolicies`, `logs:DescribeLogGroups`, `xray:PutTraceSegments`, `xray:PutTelemetryRecords`, `xray:GetSamplingRules`, `xray:GetSamplingTargets` | `*` |
| `RecordPricesFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `RecordPricesFunction` | `AllowReadExpenseForPriceSync` | `dynamodb:GetItem` | `!GetAtt:ExpensesTable.Arn` |
| `RecordPricesFunction` | `AllowManagePriceItemsAndObservations` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:DeleteItem`, `dynamodb:Query`, `dynamodb:BatchWriteItem` | `!GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn; !Sub:${PriceObservationsTable.Arn}/index/ByExpenseId` |
| `RecordPricesFunction` | `AllowIncrementPriceLlmDailyCounter` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `RecordPricesFunction` | `AllowInvokeOptionalPriceLlmModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${CategorizerModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${CategorizerModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `RecordPricesFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `ReviewApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `ReviewApiFunction` | `AllowExpenseReadWriteAndBatch` | `dynamodb:GetItem`, `dynamodb:UpdateItem`, `dynamodb:Query`, `dynamodb:BatchWriteItem` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDupHash; !Sub:${ExpensesTable.Arn}/index/ByVendorKey` |
| `ReviewApiFunction` | `AllowGetReceiptMetadata` | `dynamodb:GetItem` | `!GetAtt:ReceiptsTable.Arn` |
| `ReviewApiFunction` | `AllowReadWriteCategories` | `dynamodb:Query`, `dynamodb:PutItem` | `!GetAtt:CategoriesTable.Arn` |
| `ReviewApiFunction` | `AllowReadWriteCorrections` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:CorrectionsTable.Arn` |
| `ReviewApiFunction` | `AllowPresignOriginalReceipt` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/uploads/*` |
| `ReviewApiFunction` | `AllowSyncPriceMemoryOnEdit` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:DeleteItem`, `dynamodb:Query`, `dynamodb:BatchWriteItem` | `!GetAtt:PriceItemsTable.Arn; !GetAtt:PriceObservationsTable.Arn; !Sub:${PriceObservationsTable.Arn}/index/ByExpenseId` |
| `SaveExpenseFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `SaveExpenseFunction` | `AllowPutExpenseRecord` | `dynamodb:PutItem`, `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDupHash; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `SubscriptionsApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `SubscriptionsApiFunction` | `AllowManageSubscriptions` | `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem` | `!GetAtt:SubscriptionsTable.Arn` |
| `SubscriptionsApiFunction` | `AllowReadExpensesForSubscriptions` | `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDate` |
| `SubscriptionsApiFunction` | `AllowUpsertSubscriptionInsights` | `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:InsightsTable.Arn` |
| `SubscriptionsApiFunction` | `AllowRateLimitSubscriptionsRefresh` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `UserPrefsFunction` | `AllowReadWriteOwnUserPrefs` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` | `!GetAtt:UserPrefsTable.Arn` |
| `UserPrefsFunction` | `AllowRateLimitTestEmail` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `ValidateFunction` | `AllowQueryDupHashIndex` | `dynamodb:Query` | `!GetAtt:ExpensesTable.Arn; !Sub:${ExpensesTable.Arn}/index/ByDupHash` |
| `VoiceEditFunction` | `AllowReadExpenseOnly` | `dynamodb:GetItem` | `!GetAtt:ExpensesTable.Arn` |
| `VoiceEditFunction` | `AllowReadSeedUserCategories` | `dynamodb:Query`, `dynamodb:PutItem` | `!GetAtt:CategoriesTable.Arn` |
| `VoiceEditFunction` | `AllowIncrementVoiceEditCounter` | `dynamodb:UpdateItem` | `!GetAtt:UsageCountersTable.Arn` |
| `VoiceEditFunction` | `AllowInvokeVoiceEditModel` | `bedrock:InvokeModel` | `!Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/${ChatModelId}; !Sub:arn:${AWS::Partition}:bedrock:us-east-1::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-east-2::foundation-model/*; !Sub:arn:${AWS::Partition}:bedrock:us-west-2::foundation-model/*` |
| `VoiceEditFunction` | `AllowReadGeminiApiKeyFromSsm` | `ssm:GetParameter` | `!Sub:arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}` |
| `WarrantyApiFunction` | `AllowCheckUserDeletionStatus` | `dynamodb:GetItem` | `!GetAtt:UserPrefsTable.Arn` |
| `WarrantyApiFunction` | `AllowManageOwnWarrantyItems` | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem`, `dynamodb:Query` | `!GetAtt:WarrantyItemsTable.Arn` |
| `WarrantyApiFunction` | `AllowReadExpenseForManualWarrantyAdd` | `dynamodb:GetItem` | `!GetAtt:ExpensesTable.Arn` |
| `WarrantyApiFunction` | `AllowReadOriginalAndVaultProofs` | `s3:GetObject` | `!Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/uploads/*; !Sub:arn:${AWS::Partition}:s3:::receipt-agent-${Environment}-receipts-${AWS::AccountId}-${AWS::Region}/vault/*` |
