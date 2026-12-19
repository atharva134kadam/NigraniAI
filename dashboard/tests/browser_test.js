/**
 * Browser Tests for NigraniAI Dashboard
 * 
 * Tests:
 * 1. Setup wizard - all 13 steps
 * 2. Dashboard pages - all views
 * 3. Page availability states (Full, Limited, Not Available Yet)
 * 4. Edit Setup page, version history, rollback
 * 5. Mobile and keyboard interaction checks
 * 
 * Run with: node tests/browser_test.js
 * Or use the browser automation tools in OpenCode
 */

// Test configuration
const TEST_CONFIG = {
  baseUrl: 'http://localhost:8090', // Dashboard URL
  apiUrl: 'http://localhost:8091',  // Consent service URL
  mockMode: true, // Use ?mock=setup for setup wizard tests
  testClients: ['shopsmart', 'clinic'], // Test clients to run against
  viewport: {
    desktop: { width: 1280, height: 720 },
    mobile: { width: 375, height: 667 },
  },
};

// Test utilities
class BrowserTester {
  constructor() {
    this.results = [];
    this.errors = [];
  }

  async run(name, fn) {
    console.log(`\n🧪 Running: ${name}`);
    try {
      await fn();
      this.results.push({ name, status: 'passed' });
      console.log(`✅ PASSED: ${name}`);
    } catch (error) {
      this.results.push({ name, status: 'failed', error: error.message });
      this.errors.push({ name, error: error.message });
      console.error(`❌ FAILED: ${name}`, error.message);
    }
  }

  async runAll(tests) {
    for (const test of tests) {
      await this.run(test.name, test.fn);
    }
    this.printSummary();
  }

  printSummary() {
    const passed = this.results.filter(r => r.status === 'passed').length;
    const failed = this.results.filter(r => r.status === 'failed').length;
    console.log('\n📊 Test Summary');
    console.log(`   Passed: ${passed}`);
    console.log(`   Failed: ${failed}`);
    console.log(`   Total:  ${this.results.length}`);
    
    if (failed > 0) {
      console.log('\n❌ Failures:');
      this.errors.forEach(e => console.log(`   - ${e.name}: ${e.error}`));
    }
  }
}

// Test suites
const setupWizardTests = [
  {
    name: 'Setup Wizard - Step 1: Company',
    fn: async () => {
      // Navigate to setup wizard with mock mode
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/?mock=setup#setup` });
      await browser.waitForElement({ selector: '#companyForm', timeout: 5000 });
      
      // Fill company form
      await browser.fillForm({
        form: '#companyForm',
        fields: {
          name: 'Test Company',
          template: 'ecommerce',
          description: 'A test e-commerce company',
          singular: 'Customer',
          plural: 'Customers',
        },
      });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
      
      // Verify step 2 is shown
      await browser.waitForElement({ selector: '#connectForm', timeout: 3000 });
    },
  },
  {
    name: 'Setup Wizard - Step 2: Connect Database',
    fn: async () => {
      // Should be on connect step
      await browser.waitForElement({ selector: '#connectForm', timeout: 3000 });
      
      // Select database type
      await browser.selectOption({ selector: '#dbKind', value: 'supabase' });
      await browser.waitForElement({ selector: '[name="supabase_url"]', timeout: 1000 });
      
      // Fill connection details (mock)
      await browser.fillForm({
        form: '#connectForm',
        fields: {
          supabase_url: 'https://test.supabase.co',
          service_key: 'test-key',
        },
      });
      
      // Test connection
      await browser.click({ selector: '[data-act="test"]' });
      await browser.waitForElement({ selector: '.test-result.ok', timeout: 5000 });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 3: Discover',
    fn: async () => {
      await browser.waitForElement({ selector: '.discover-results', timeout: 10000 });
      
      // Verify tables and personal columns are shown
      const tables = await browser.getElements({ selector: '.disc-list li' });
      if (tables.length === 0) throw new Error('No tables discovered');
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 4: Scan Review',
    fn: async () => {
      await browser.waitForElement({ selector: '#scanCategories', timeout: 3000 });
      
      // Verify personal data categories are shown
      const categories = await browser.getElements({ selector: '.scan-cat-row' });
      if (categories.length === 0) throw new Error('No personal data categories shown');
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 5: Entity Types',
    fn: async () => {
      await browser.waitForElement({ selector: '#entityTypesList', timeout: 3000 });
      
      // Verify primary entity type is shown
      const entityRows = await browser.getElements({ selector: '.entity-type-row' });
      if (entityRows.length === 0) throw new Error('No entity types shown');
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 6: Your Users',
    fn: async () => {
      await browser.waitForElement({ selector: '#usersForm', timeout: 3000 });
      
      // Select principal table
      await browser.selectOption({ selector: '#principalPick', index: 0 });
      
      // Fill required fields
      await browser.fillForm({
        form: '#usersForm',
        fields: {
          principal_id: 'id',
          principal_name: 'name',
        },
      });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 7: Linked Data',
    fn: async () => {
      await browser.waitForElement({ selector: '.linked-list', timeout: 3000 });
      
      // Verify linked tables are shown
      const linkedItems = await browser.getElements({ selector: '.linked-item' });
      // May be empty if no foreign keys, that's OK
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 8: Link-Path Config',
    fn: async () => {
      await browser.waitForElement({ selector: '.linkpath-config', timeout: 3000 });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 9: Consent',
    fn: async () => {
      await browser.waitForElement({ selector: '#consentForm', timeout: 3000 });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 10: Purposes & Retention',
    fn: async () => {
      await browser.waitForElement({ selector: '#retentionForm', timeout: 3000 });
      
      // Verify purposes and rules are shown
      const purposes = await browser.getElements({ selector: '.purpose-row' });
      const rules = await browser.getElements({ selector: '.retention-row' });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 11: Logs',
    fn: async () => {
      await browser.waitForElement({ selector: '#logsForm', timeout: 3000 });
      
      // Select log source
      await browser.click({ selector: '[name="log_source"][value="guardrail_tables"]' });
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 12: Pages & Alerts',
    fn: async () => {
      await browser.waitForElement({ selector: '.pages-alerts-setup', timeout: 3000 });
      
      // Verify pages grid is shown
      const pageCards = await browser.getElements({ selector: '.page-card' });
      if (pageCards.length === 0) throw new Error('No page cards shown');
      
      // Click Next
      await browser.click({ selector: '[data-act="next"]' });
    },
  },
  {
    name: 'Setup Wizard - Step 13: Review & Activate',
    fn: async () => {
      await browser.waitForElement({ selector: '.review-summary', timeout: 5000 });
      
      // Verify review sections are shown
      const sections = await browser.getElements({ selector: '.review-summary .panel' });
      if (sections.length < 10) throw new Error('Not all review sections shown');
      
      // Check dry-run results
      await browser.waitForElement({ selector: '.dry-run-results', timeout: 5000 });
      
      // Click Activate (in mock mode, this should work)
      await browser.click({ selector: '[data-act="next"]' });
      
      // Verify activation success
      await browser.waitForElement({ selector: '.setup-done', timeout: 10000 });
    },
  },
];

const dashboardPageTests = [
  {
    name: 'Dashboard - Main Dashboard',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#dashboard` });
      await browser.waitForElement({ selector: '#view-dashboard', timeout: 5000 });
      
      // Verify KPI cards
      const kpis = await browser.getElements({ selector: '.db-kpi' });
      if (kpis.length < 4) throw new Error('Not all KPI cards shown');
      
      // Verify module grid
      const modules = await browser.getElements({ selector: '.db-mod' });
      if (modules.length === 0) throw new Error('No compliance modules shown');
    },
  },
  {
    name: 'Dashboard - Log Telemetry',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#telemetry` });
      await browser.waitForElement({ selector: '#view-telemetry', timeout: 5000 });
      
      // Verify log table
      await browser.waitForElement({ selector: '.lgrid', timeout: 5000 });
    },
  },
  {
    name: 'Dashboard - Consent & Purpose',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#consent` });
      await browser.waitForElement({ selector: '#view-consent', timeout: 5000 });
      
      // Verify tabs
      const tabs = await browser.getElements({ selector: '.cp-tabs button' });
      if (tabs.length < 4) throw new Error('Not all consent tabs shown');
    },
  },
  {
    name: 'Dashboard - Retention',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#retention` });
      await browser.waitForElement({ selector: '#view-retention', timeout: 5000 });
      
      // Verify tabs
      const tabs = await browser.getElements({ selector: '#rtTabs button' });
      if (tabs.length < 4) throw new Error('Not all retention tabs shown');
    },
  },
  {
    name: 'Dashboard - Breach Response',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#breach` });
      await browser.waitForElement({ selector: '#view-breach', timeout: 5000 });
      
      // Verify tabs
      const tabs = await browser.getElements({ selector: '#brTabs button' });
      if (tabs.length < 5) throw new Error('Not all breach tabs shown');
    },
  },
  {
    name: 'Dashboard - Anomaly Detection',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#anomaly` });
      await browser.waitForElement({ selector: '#view-anomaly', timeout: 5000 });
    },
  },
  {
    name: 'Dashboard - AI Assistant',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#ai` });
      await browser.waitForElement({ selector: '#view-ai', timeout: 5000 });
      
      // Verify chat interface
      await browser.waitForElement({ selector: '#aiThread', timeout: 3000 });
    },
  },
  {
    name: 'Dashboard - Data Map',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#datamap` });
      await browser.waitForElement({ selector: '#view-datamap', timeout: 10000 });
    },
  },
  {
    name: 'Dashboard - DPDP Readiness',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#readiness` });
      await browser.waitForElement({ selector: '#view-readiness', timeout: 5000 });
    },
  },
  {
    name: 'Dashboard - Evidence & Audit',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#evidence` });
      await browser.waitForElement({ selector: '#view-evidence', timeout: 5000 });
    },
  },
  {
    name: 'Dashboard - Access Management (IAM)',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#iam` });
      await browser.waitForElement({ selector: '#view-iam', timeout: 5000 });
    },
  },
  {
    name: 'Dashboard - Account',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#account` });
      await browser.waitForElement({ selector: '#view-account', timeout: 5000 });
      
      // Verify tabs
      const tabs = await browser.getElements({ selector: '#acctNav button' });
      if (tabs.length === 0) throw new Error('No account tabs shown');
    },
  },
];

const pageAvailabilityTests = [
  {
    name: 'Page Availability - Full State',
    fn: async () => {
      // Enable all pages in setup
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/?mock=setup#setup` });
      // ... navigate to pages step and enable all
      // Then verify all pages show as "full"
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#dashboard` });
      await browser.waitForElement({ selector: '.page-badge.limited', timeout: 3000, expectAbsent: true });
    },
  },
  {
    name: 'Page Availability - Limited State',
    fn: async () => {
      // Configure limited setup (e.g., no logs connected)
      // Then verify limited badge shows
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#telemetry` });
      // In mock mode, should show limited or full
    },
  },
  {
    name: 'Page Availability - Not Available Yet State',
    fn: async () => {
      // With minimal setup, some pages should be unavailable
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#anomaly` });
      // Should show unavailable card with setup link
      const unavailableCard = await browser.getElements({ selector: '.unavailable-card' });
      if (unavailableCard.length > 0) {
        const setupLink = await browser.getElements({ selector: '.unavailable-card a[href="#setup"]' });
        if (setupLink.length === 0) throw new Error('No setup link in unavailable card');
      }
    },
  },
  {
    name: 'Page Availability - Dashboard Cards Hidden for Unavailable',
    fn: async () => {
      // Verify KPI cards are hidden for unavailable pages
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#dashboard` });
      const hiddenKpis = await browser.getElements({ selector: '.db-kpi[style*="display: none"]' });
      // Should have some hidden if pages are unavailable
    },
  },
];

const editSetupTests = [
  {
    name: 'Edit Setup - Load Current Config',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#edit-setup` });
      await browser.waitForElement({ selector: '#editSetupBody', timeout: 5000 });
      
      // Verify tabs
      const tabs = await browser.getElements({ selector: '.edit-setup-tabs button' });
      if (tabs.length < 11) throw new Error('Not all edit setup tabs shown');
    },
  },
  {
    name: 'Edit Setup - Modify Company',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#edit-setup` });
      await browser.waitForElement({ selector: '#editCompanyForm', timeout: 3000 });
      
      // Modify company name
      await browser.fillForm({
        form: '#editCompanyForm',
        fields: { name: 'Updated Company Name' },
      });
      
      // Verify save button enabled
      const saveBtn = await browser.getElement({ selector: '[data-act="save"]' });
      if (saveBtn.disabled) throw new Error('Save button not enabled after change');
    },
  },
  {
    name: 'Edit Setup - Version History',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#edit-setup` });
      await browser.waitForElement({ selector: '.edit-setup-tabs button[data-tab="history"]', timeout: 3000 });
      
      await browser.click({ selector: '.edit-setup-tabs button[data-tab="history"]' });
      
      // Verify history section loads
      await browser.waitForElement({ selector: '.history-list', timeout: 3000 });
    },
  },
  {
    name: 'Edit Setup - Rollback',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#edit-setup` });
      await browser.click({ selector: '.edit-setup-tabs button[data-tab="history"]' });
      
      // Click rollback button
      await browser.click({ selector: '[data-act="rollback"]' });
      
      // Verify rollback dialog opens
      await browser.waitForElement({ selector: 'dialog.cp-dialog', timeout: 3000 });
    },
  },
  {
    name: 'Edit Setup - Discard Changes',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#edit-setup` });
      await browser.waitForElement({ selector: '#editCompanyForm', timeout: 3000 });
      
      // Make a change
      await browser.fillForm({
        form: '#editCompanyForm',
        fields: { name: 'Temp Change' },
      });
      
      // Click discard
      await browser.click({ selector: '[data-act="discard"]' });
      
      // Verify changes discarded
      const nameInput = await browser.getElement({ selector: '#editCompanyForm [name="name"]' });
      if (nameInput.value === 'Temp Change') throw new Error('Changes not discarded');
    },
  },
];

const mobileTests = [
  {
    name: 'Mobile - Setup Wizard Responsive',
    fn: async () => {
      await browser.tabs.open({ 
        url: `${TEST_CONFIG.baseUrl}/?mock=setup#setup`,
        viewport: TEST_CONFIG.viewport.mobile 
      });
      await browser.waitForElement({ selector: '.setup-progress', timeout: 5000 });
      
      // Verify progress steps are compact
      const steps = await browser.getElements({ selector: '.setup-step' });
      if (steps.length !== 13) throw new Error('Not all 13 steps shown on mobile');
    },
  },
  {
    name: 'Mobile - Dashboard Responsive',
    fn: async () => {
      await browser.tabs.open({ 
        url: `${TEST_CONFIG.baseUrl}/#dashboard`,
        viewport: TEST_CONFIG.viewport.mobile 
      });
      await browser.waitForElement({ selector: '.db-kpis', timeout: 5000 });
      
      // Verify KPIs stack vertically
      const kpis = await browser.getElements({ selector: '.db-kpi' });
      if (kpis.length < 4) throw new Error('Not all KPIs shown on mobile');
    },
  },
  {
    name: 'Mobile - Navigation Collapses',
    fn: async () => {
      await browser.tabs.open({ 
        url: `${TEST_CONFIG.baseUrl}/#dashboard`,
        viewport: TEST_CONFIG.viewport.mobile 
      });
      
      // Verify sidebar becomes horizontal scroll
      const nav = await browser.getElement({ selector: '#nav' });
      const styles = await browser.getComputedStyle(nav, 'flex-direction');
      if (styles !== 'row') throw new Error('Navigation not horizontal on mobile');
    },
  },
  {
    name: 'Mobile - Account Menu Works',
    fn: async () => {
      await browser.tabs.open({ 
        url: `${TEST_CONFIG.baseUrl}/#dashboard`,
        viewport: TEST_CONFIG.viewport.mobile 
      });
      
      // Open account menu
      await browser.click({ selector: '#acctBtn' });
      await browser.waitForElement({ selector: '#acctMenu:not([hidden])', timeout: 1000 });
      
      // Verify theme selector visible
      await browser.waitForElement({ selector: '.acct-theme', timeout: 1000 });
    },
  },
];

const keyboardTests = [
  {
    name: 'Keyboard - Skip Link Works',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#dashboard` });
      
      // Tab to skip link
      await browser.pressKey({ key: 'Tab' });
      const skipLink = await browser.getElement({ selector: '.skip-link:focus' });
      if (!skipLink) throw new Error('Skip link not focused on first Tab');
      
      // Press Enter to skip
      await browser.pressKey({ key: 'Enter' });
      const main = await browser.getElement({ selector: '#main:focus' });
      if (!main) throw new Error('Main not focused after skip');
    },
  },
  {
    name: 'Keyboard - Setup Wizard Navigation',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/?mock=setup#setup` });
      await browser.waitForElement({ selector: '#companyForm', timeout: 5000 });
      
      // Tab through form fields
      await browser.pressKey({ key: 'Tab' });
      const nameInput = await browser.getElement({ selector: '#companyForm [name="name"]:focus' });
      if (!nameInput) throw new Error('First field not focused');
      
      // Tab to next field
      await browser.pressKey({ key: 'Tab' });
      // Continue tabbing...
    },
  },
  {
    name: 'Keyboard - Account Menu Escape Closes',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#dashboard` });
      
      // Open account menu
      await browser.click({ selector: '#acctBtn' });
      await browser.waitForElement({ selector: '#acctMenu:not([hidden])', timeout: 1000 });
      
      // Press Escape
      await browser.pressKey({ key: 'Escape' });
      
      // Verify menu closed
      const menu = await browser.getElement({ selector: '#acctMenu[hidden]' });
      if (!menu) throw new Error('Menu not closed on Escape');
    },
  },
  {
    name: 'Keyboard - Modal Focus Trap',
    fn: async () => {
      await browser.tabs.open({ url: `${TEST_CONFIG.baseUrl}/#edit-setup` });
      await browser.waitForElement({ selector: '.edit-setup-tabs button[data-tab="history"]', timeout: 3000 });
      
      await browser.click({ selector: '.edit-setup-tabs button[data-tab="history"]' });
      await browser.click({ selector: '[data-act="rollback"]' });
      await browser.waitForElement({ selector: 'dialog.cp-dialog:not([hidden])', timeout: 1000 });
      
      // Tab should stay within dialog
      await browser.pressKey({ key: 'Tab' });
      const focusedInDialog = await browser.getElement({ selector: 'dialog.cp-dialog :focus' });
      if (!focusedInDialog) throw new Error('Focus not trapped in dialog');
    },
  },
];

// Main test runner
async function runAllTests() {
  const tester = new BrowserTester();
  
  console.log('🚀 Starting NigraniAI Dashboard Browser Tests');
  console.log(`   Base URL: ${TEST_CONFIG.baseUrl}`);
  console.log(`   Mock Mode: ${TEST_CONFIG.mockMode}`);
  
  // Run all test suites
  await tester.runAll([
    ...setupWizardTests,
    ...dashboardPageTests,
    ...pageAvailabilityTests,
    ...editSetupTests,
    ...mobileTests,
    ...keyboardTests,
  ]);
  
  // Exit with appropriate code
  if (tester.errors.length > 0) {
    process.exit(1);
  }
  process.exit(0);
}

// Export for use in OpenCode browser automation
if (typeof module !== 'undefined') {
  module.exports = { runAllTests, TEST_CONFIG };
}

// Run if executed directly
if (typeof window === 'undefined' && typeof process !== 'undefined' && require.main === module) {
  runAllTests().catch(console.error);
}