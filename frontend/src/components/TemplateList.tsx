import { useState, useEffect } from 'react';
import { Mail, Calendar, Eye, Code } from 'lucide-react';
import { getResourceManager } from '../services/resourceManager';
import { dashboardController, useDashboard } from '../agui/dashboardController';
import { RefreshButton } from './RefreshButton';
import type { EmailTemplate } from '../types';
import './ResourceList.css';

export function TemplateList() {
  const [templates, setTemplates] = useState<EmailTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedTemplate, setSelectedTemplate] = useState<EmailTemplate | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const { focusedId, refreshTick, backToListTick } = useDashboard();

  // nav_command{action:'list'} (or 'deleted') asks us to show the list
  // — close any open detail. The first tick value is 0, so we only
  // react to bumps. Skipped on first mount.
  useEffect(() => {
    if (backToListTick === 0) return;
    setSelectedTemplate(null);
  }, [backToListTick]);

  useEffect(() => {
    loadTemplates();
  }, [refreshTick]);

  // Detail-view refresh: refetch the selected template by id.
  useEffect(() => {
    if (!selectedTemplate || refreshTick === 0) return;
    let cancelled = false;
    getResourceManager()
      .getTemplate(selectedTemplate.template_id)
      .then((fresh) => {
        if (!cancelled && fresh) setSelectedTemplate(fresh);
      });
    return () => { cancelled = true; };
  }, [refreshTick]);

  // Agent-driven focus: when nav_command{action:'focus', type:template, id}
  // fires. First check the loaded list; if the template isn't visible
  // (just created, paged out), fetch by id so the detail still opens.
  useEffect(() => {
    if (!focusedId) return;
    // If the currently-open detail IS the focused one, just consume
    // the signal and stop. Otherwise re-target — agent asked for a
    // different template while a detail was already open.
    if (
      selectedTemplate &&
      (selectedTemplate.template_id === focusedId || selectedTemplate.name === focusedId)
    ) {
      dashboardController.consumeFocus();
      return;
    }
    const target = templates.find(
      (t) => t.template_id === focusedId || t.name === focusedId,
    );
    if (target) {
      dashboardController.consumeFocus();
      void handleTemplateClick(target);
      return;
    }
    let cancelled = false;
    getResourceManager()
      .getTemplate(focusedId)
      .then((fetched) => {
        if (cancelled || !fetched) return;
        dashboardController.consumeFocus();
        setSelectedTemplate(fetched);
      });
    return () => {
      cancelled = true;
    };
    // We intentionally don't depend on handleTemplateClick — it's
    // declared inside the component and changes identity on every
    // render. Capturing `templates` + `focusedId` is sufficient.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusedId, templates, selectedTemplate]);

  const loadTemplates = async () => {
    setLoading(true);
    try {
      const manager = getResourceManager();
      const data = await manager.listTemplates(100);
      setTemplates(data);
    } catch (error) {
      console.error('Failed to load templates:', error);
    } finally {
      setLoading(false);
    }
  };

  const handleTemplateClick = async (template: EmailTemplate) => {
    setLoadingDetail(true);
    try {
      const manager = getResourceManager();
      const fullTemplate = await manager.getTemplate(template.template_id);
      if (fullTemplate) {
        setSelectedTemplate(fullTemplate);
      }
    } catch (error) {
      console.error('Failed to load template details:', error);
    } finally {
      setLoadingDetail(false);
    }
  };

  if (loading) {
    return <div className="loading">Loading templates...</div>;
  }

  if (loadingDetail) {
    return <div className="loading">Loading template details...</div>;
  }

  if (selectedTemplate) {
    return <TemplateDetail template={selectedTemplate} onBack={() => setSelectedTemplate(null)} />;
  }

  return (
    <div className="resource-list">
      <div className="resource-filters">
        <span className="result-count">{templates.length} templates</span>
        <RefreshButton title="Refresh templates" />
      </div>

      {templates.length === 0 ? (
        <div className="empty-state">No templates found</div>
      ) : (
        <div className="resource-grid">
          {templates.map((template) => (
            <div 
              key={template.template_id} 
              className="resource-card"
              onClick={() => handleTemplateClick(template)}
            >
              <div className="resource-card-header">
                <h3>{template.name}</h3>
              </div>
              
              <div className="template-subject">
                <Mail size={14} />
                <span>{template.subject}</span>
              </div>

              {template.description && (
                <div
                  className="template-description"
                  style={{
                    fontSize: '0.8125rem',
                    color: '#6b7280',
                    margin: '0.5rem 0',
                    overflow: 'hidden',
                    display: '-webkit-box',
                    WebkitLineClamp: 2,
                    WebkitBoxOrient: 'vertical',
                  }}
                >
                  {template.description}
                </div>
              )}

              <div className="resource-meta">
                {template.variables && template.variables.length > 0 && (
                  <div className="meta-item">
                    <span>{template.variables.length} variables</span>
                  </div>
                )}
                <div className="meta-item">
                  <Calendar size={14} />
                  <span>{new Date(template.created_at).toLocaleDateString()}</span>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function TemplateDetail({ template, onBack }: { template: EmailTemplate; onBack: () => void }) {
  const [viewMode, setViewMode] = useState<'preview' | 'html' | 'text'>('preview');

  return (
    <div className="resource-detail">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.75rem' }}>
        <button onClick={onBack} className="back-button" style={{ marginBottom: 0 }}>← Back to list</button>
        <RefreshButton title="Refresh template" inline={false} />
      </div>

      <div className="detail-header">
        <h2>{template.name}</h2>
      </div>

      <div className="detail-section">
        <h3>Basic Information</h3>
        <div className="detail-grid">
          <div className="detail-item">
            <label>Template ID</label>
            <span style={{ fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.8125rem', overflowWrap: 'anywhere' }}>
              {template.template_id}
            </span>
          </div>
          <div className="detail-item">
            <label>Subject</label>
            <span>{template.subject}</span>
          </div>
          {template.created_at && (
            <div className="detail-item">
              <label>Created</label>
              <span>{new Date(template.created_at).toLocaleString()}</span>
            </div>
          )}
          {template.updated_at && (
            <div className="detail-item">
              <label>Updated</label>
              <span>{new Date(template.updated_at).toLocaleString()}</span>
            </div>
          )}
          {template.category && (
            <div className="detail-item">
              <label>Category</label>
              <span>{template.category}</span>
            </div>
          )}
        </div>
        {template.description && (
          <div className="detail-item full-width" style={{ marginTop: '1rem' }}>
            <label>Description</label>
            <span style={{ whiteSpace: 'pre-wrap' }}>{template.description}</span>
          </div>
        )}
        {template.tags && template.tags.length > 0 && (
          <div className="detail-item full-width" style={{ marginTop: '1rem' }}>
            <label>Tags</label>
            <div className="variable-tags">
              {template.tags.map((t, i) => (
                <span key={i} className="variable-tag">{t}</span>
              ))}
            </div>
          </div>
        )}
        {template.variables && template.variables.length > 0 && (
          <div className="detail-item full-width" style={{ marginTop: '1rem' }}>
            <label>Variables</label>
            <div className="variable-tags">
              {template.variables.map((v, i) => (
                <span key={i} className="variable-tag">{v}</span>
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="detail-section">
        <div className="section-header-with-tabs">
          <h3>Content</h3>
          <div className="view-mode-tabs">
            <button 
              className={viewMode === 'preview' ? 'active' : ''}
              onClick={() => setViewMode('preview')}
            >
              <Eye size={16} /> Preview
            </button>
            <button 
              className={viewMode === 'html' ? 'active' : ''}
              onClick={() => setViewMode('html')}
            >
              <Code size={16} /> HTML
            </button>
            <button 
              className={viewMode === 'text' ? 'active' : ''}
              onClick={() => setViewMode('text')}
            >
              <Mail size={16} /> Text
            </button>
          </div>
        </div>

        {viewMode === 'preview' ? (
          !template.html_content ? (
            <div className="empty-state">No HTML content available</div>
          ) : (
            <div className="template-preview">
              <iframe
                srcDoc={template.html_content}
                style={{
                  width: '100%',
                  minHeight: '500px',
                  border: '1px solid #e5e7eb',
                  borderRadius: '8px',
                }}
                sandbox=""
                title="Template Preview"
              />
            </div>
          )
        ) : viewMode === 'html' ? (
          !template.html_content ? (
            <div className="empty-state">No HTML content available</div>
          ) : (
            <div className="code-block">
              <pre>{template.html_content}</pre>
            </div>
          )
        ) : (
          !template.text_content ? (
            <div className="empty-state">No text content available</div>
          ) : (
            <div className="code-block text-content">
              <pre>{template.text_content}</pre>
            </div>
          )
        )}
      </div>
    </div>
  );
}
