import { LightningElement, api, wire } from 'lwc';
import { getRecord, getFieldValue } from 'lightning/uiRecordApi';

// Contact sentiment fields
import SENTIMENT_SCORE from '@salesforce/schema/Contact.Sentiment_Score__c';
import SENTIMENT_LABEL from '@salesforce/schema/Contact.Sentiment_Label__c';
import SENTIMENT_SUMMARY from '@salesforce/schema/Contact.Sentiment_Summary__c';
import LAST_ANALYSIS from '@salesforce/schema/Contact.Last_Sentiment_Analysis__c';
import COMM_COUNT from '@salesforce/schema/Contact.Analyzed_Communications__c';
import CONTACT_NAME from '@salesforce/schema/Contact.Name';

const FIELDS = [
    SENTIMENT_SCORE,
    SENTIMENT_LABEL,
    SENTIMENT_SUMMARY,
    LAST_ANALYSIS,
    COMM_COUNT,
    CONTACT_NAME,
];

/**
 * contactSentimentCard
 * ====================
 * Displays the AI-powered sentiment analysis results on a Contact record page.
 * Shows a sentiment gauge, label badge, summary, and key metrics.
 * 
 * Place this component on the Contact Lightning Record Page via App Builder.
 */
export default class ContactSentimentCard extends LightningElement {
    @api recordId;

    @wire(getRecord, { recordId: '$recordId', fields: FIELDS })
    contact;

    // ─── Computed Properties ─────────────────────────────────

    get contactName() {
        return getFieldValue(this.contact.data, CONTACT_NAME) || 'Unknown';
    }

    get sentimentScore() {
        const score = getFieldValue(this.contact.data, SENTIMENT_SCORE);
        return score !== null && score !== undefined ? score : null;
    }

    get sentimentLabel() {
        return getFieldValue(this.contact.data, SENTIMENT_LABEL) || 'Not Analyzed';
    }

    get sentimentSummary() {
        return getFieldValue(this.contact.data, SENTIMENT_SUMMARY) || 'No sentiment analysis has been performed yet.';
    }

    get lastAnalysis() {
        const dt = getFieldValue(this.contact.data, LAST_ANALYSIS);
        if (!dt) return 'Never';
        return new Date(dt).toLocaleString();
    }

    get communicationsCount() {
        return getFieldValue(this.contact.data, COMM_COUNT) || 0;
    }

    get hasData() {
        return this.sentimentScore !== null;
    }

    get isLoading() {
        return !this.contact.data && !this.contact.error;
    }

    get hasError() {
        return !!this.contact.error;
    }

    // ─── Sentiment Visual Properties ─────────────────────────

    get scoreDisplayValue() {
        if (this.sentimentScore === null) return '—';
        return (this.sentimentScore * 100).toFixed(0);
    }

    get scorePercentage() {
        if (this.sentimentScore === null) return 50;
        // Map -1..1 to 0..100
        return Math.round((this.sentimentScore + 1) * 50);
    }

    get sentimentEmoji() {
        const score = this.sentimentScore;
        if (score === null) return '❓';
        if (score >= 0.5) return '😊';
        if (score >= 0.1) return '🙂';
        if (score >= -0.1) return '😐';
        if (score >= -0.5) return '😟';
        return '😠';
    }

    get labelBadgeClass() {
        const label = this.sentimentLabel.toLowerCase();
        const base = 'sentiment-badge';
        switch (label) {
            case 'positive': return `${base} badge-positive`;
            case 'negative': return `${base} badge-negative`;
            case 'mixed': return `${base} badge-mixed`;
            case 'neutral': return `${base} badge-neutral`;
            default: return `${base} badge-default`;
        }
    }

    get gaugeColor() {
        const score = this.sentimentScore;
        if (score === null) return '#94a3b8';
        if (score >= 0.5) return '#22c55e';
        if (score >= 0.1) return '#86efac';
        if (score >= -0.1) return '#fbbf24';
        if (score >= -0.5) return '#f97316';
        return '#ef4444';
    }

    get gaugeGradientStyle() {
        const pct = this.scorePercentage;
        const color = this.gaugeColor;
        return `background: linear-gradient(90deg, ${color} ${pct}%, #e2e8f0 ${pct}%); height: 8px; border-radius: 4px;`;
    }

    get riskIndicator() {
        const score = this.sentimentScore;
        if (score === null) return { label: 'Unknown', icon: 'utility:help', class: 'risk-unknown' };
        if (score >= 0.3) return { label: 'Low Risk', icon: 'utility:success', class: 'risk-low' };
        if (score >= -0.3) return { label: 'Monitor', icon: 'utility:warning', class: 'risk-medium' };
        return { label: 'High Risk', icon: 'utility:error', class: 'risk-high' };
    }
}
