import { useState } from 'react';
import { CheckCircle, XCircle, AlertTriangle, Eye, FileText, CheckSquare } from 'lucide-react';
import { ResourceModal } from './ResourceModal';
import type { CampaignConfirmationData } from '../types';
import './CampaignConfirmationModal.css';

interface Props {
  data: CampaignConfirmationData | null;
  isOpen: boolean;
  onConfirm: () => void;
  onReject: () => void;
  isProcessing?: boolean;
}

export function CampaignConfirmationModal({ data, isOpen, onConfirm, onReject, isProcessing = false }: Props) {
  const [activeTab, setActiveTab] = useState<'summary' | 'preview' | 'validation'>('summary');
  
  if (!data) return null;
  
  const { campaign_details, validation, html_preview, action_type, schedule_time, action_details } = data;
  
  return (
    <ResourceModal isOpen={isOpen} onClose={onReject} title="🚀 Confirm Campaign Launch">
      <div className="confirmation-modal">
        {/* Header with campaign name and status */}
        <div className="confirmation-header">
          <h2>{campaign_details.name}</h2>
          <div className="validation-badge">
            {validation.is_valid ? (
              <span className="badge-success">
                <CheckCircle size={16} /> Ready to Launch
              </span>
            ) : (
              <span className="badge-error">
                <XCircle size={16} /> Validation Failed
              </span>
            )}
          </div>
        </div>

        {/* Tabs */}
        <div className="confirmation-tabs">
          <button
            className={`tab-button ${activeTab === 'summary' ? 'active' : ''}`}
            onClick={() => setActiveTab('summary')}
          >
            <FileText size={16} />
            Summary
          </button>
          <button
            className={`tab-button ${activeTab === 'preview' ? 'active' : ''}`}
            onClick={() => setActiveTab('preview')}
          >
            <Eye size={16} />
            Email Preview
          </button>
          <button
            className={`tab-button ${activeTab === 'validation' ? 'active' : ''}`}
            onClick={() => setActiveTab('validation')}
          >
            <CheckSquare size={16} />
            Validation ({validation.summary.passed_checks}/{validation.summary.total_checks})
          </button>
        </div>

        {/* Tab Content */}
        <div className="tab-content">
          {activeTab === 'summary' && (
            <div className="summary-tab">
              <div className="summary-section">
                <h3>📋 Campaign Details</h3>
                <div className="detail-grid">
                  <div className="detail-item">
                    <span className="detail-label">Action:</span>
                    <span className="detail-value">{action_details.description}</span>
                  </div>
                  <div className="detail-item">
                    <span className="detail-label">Recipients:</span>
                    <span className="detail-value">{action_details.recipients}</span>
                  </div>
                  <div className="detail-item">
                    <span className="detail-label">From:</span>
                    <span className="detail-value">{action_details.sender}</span>
                  </div>
                  <div className="detail-item">
                    <span className="detail-label">Template:</span>
                    <span className="detail-value">{action_details.template}</span>
                  </div>
                  <div className="detail-item">
                    <span className="detail-label">Segment:</span>
                    <span className="detail-value">{campaign_details.segment_name}</span>
                  </div>
                  {schedule_time && (
                    <div className="detail-item">
                      <span className="detail-label">Scheduled For:</span>
                      <span className="detail-value">{new Date(schedule_time).toLocaleString()}</span>
                    </div>
                  )}
                </div>
              </div>

              {validation.warnings.length > 0 && (
                <div className="summary-section warnings-section">
                  <h3>⚠️ Warnings</h3>
                  {validation.warnings.map((warning, index) => (
                    <div key={index} className="warning-item">
                      <AlertTriangle size={16} />
                      <div>
                        <strong>{warning.check}</strong>
                        <p>{warning.message}</p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {activeTab === 'preview' && (
            <div className="preview-tab">
              <div className="preview-header">
                <h3>📧 Email Preview</h3>
                <p>This is how your email will appear to recipients</p>
              </div>
              <div className="email-preview-container">
                <iframe
                  srcDoc={html_preview}
                  style={{
                    width: '100%',
                    minHeight: '500px',
                    border: '1px solid #e5e7eb',
                    borderRadius: '8px',
                    backgroundColor: 'white'
                  }}
                  sandbox=""
                  title="Email Preview"
                />
              </div>
            </div>
          )}

          {activeTab === 'validation' && (
            <div className="validation-tab">
              <div className="validation-summary">
                <div className="validation-stats">
                  <div className="stat-item success">
                    <CheckCircle size={24} />
                    <div>
                      <div className="stat-value">{validation.summary.passed_checks}</div>
                      <div className="stat-label">Passed</div>
                    </div>
                  </div>
                  {validation.summary.warnings_count > 0 && (
                    <div className="stat-item warning">
                      <AlertTriangle size={24} />
                      <div>
                        <div className="stat-value">{validation.summary.warnings_count}</div>
                        <div className="stat-label">Warnings</div>
                      </div>
                    </div>
                  )}
                  {validation.summary.errors_count > 0 && (
                    <div className="stat-item error">
                      <XCircle size={24} />
                      <div>
                        <div className="stat-value">{validation.summary.errors_count}</div>
                        <div className="stat-label">Errors</div>
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {validation.errors.length > 0 && (
                <div className="validation-section errors-section">
                  <h3>❌ Errors</h3>
                  {validation.errors.map((error, index) => (
                    <div key={index} className="validation-item error-item">
                      <XCircle size={16} />
                      <div>
                        <strong>{error.check}</strong>
                        <p>{error.message}</p>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {validation.warnings.length > 0 && (
                <div className="validation-section warnings-section">
                  <h3>⚠️ Warnings</h3>
                  {validation.warnings.map((warning, index) => (
                    <div key={index} className="validation-item warning-item">
                      <AlertTriangle size={16} />
                      <div>
                        <strong>{warning.check}</strong>
                        <p>{warning.message}</p>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {validation.checks_performed.length > 0 && (
                <div className="validation-section checks-section">
                  <h3>✅ All Checks</h3>
                  {validation.checks_performed.map((check, index) => (
                    <div key={index} className="validation-item check-item">
                      <CheckCircle size={16} className="check-icon" />
                      <div>
                        <strong>{check.check}</strong>
                        <p>{check.message}</p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Action Buttons */}
        <div className="confirmation-actions">
          <button
            className="btn-cancel"
            onClick={onReject}
            disabled={isProcessing}
          >
            ❌ Cancel
          </button>
          <button
            className="btn-confirm"
            onClick={onConfirm}
            disabled={!validation.is_valid || isProcessing}
          >
            {isProcessing ? (
              <>⏳ Processing...</>
            ) : (
              <>✅ Confirm & {action_type === 'execute_now' ? 'Execute Now' : 'Schedule'}</>
            )}
          </button>
        </div>
      </div>
    </ResourceModal>
  );
}
