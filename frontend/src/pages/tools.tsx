// One component per tool. Each only declares its options; ToolPage does the rest.
// Pattern: keep each option in local state, pass the controls as children and the same values as
// `params` (keys must match what the backend tool expects). Environment / entity / dry run are NOT
// set here: ToolPage adds them from the global toggles. An IdSelect left on its placeholder sends ''.
import { useState } from 'react'
import { ToolPage } from '../components/ToolPage'
import { Check, Field, FileDrop, IdSelect, Segmented } from '../components/ui'
import { useMode } from '../mode'

// Entities the loaders' duplicate precheck searches. All three on purpose: a company that already
// exists under another entity is still a duplicate, even though we only load into Outsource / Crewforce.
const QS_ENTITIES = ['outsource', 'crewforce', 'skyhawk']

/** Duplicate-precheck options shared by the two loaders (companies, contacts). */
function PrecheckOptions({ precheck, setPrecheck, loadReview, setLoadReview }: {
  precheck: boolean; setPrecheck: (v: boolean) => void; loadReview: boolean; setLoadReview: (v: boolean) => void
}) {
  return (
    <fieldset className="option-group">
      <legend>Duplicate precheck (live QuickSearch)</legend>
      <Check label="Check for duplicates before loading" checked={precheck} onChange={setPrecheck}
        hint="EXISTS rows are always skipped" />
      {precheck && <Check label="Also load REVIEW rows (possible matches)" checked={loadReview} onChange={setLoadReview} />}
    </fieldset>
  )
}

/** Duplicate check: read-only; marks rows New / Exists / Review against live API, SQL or an SSMS export. */
export function DupeCheckPage() {
  const [method, setMethod] = useState<'quicksearch' | 'sql' | 'sql-only' | 'export'>('quicksearch')
  const [entityRule, setEntityRule] = useState('auto')
  const [pdfList, setPdfList] = useState(false)
  const [loadFiles, setLoadFiles] = useState(true)
  const [exportFile, setExportFile] = useState<File | null>(null)
  // exportFile below: only sent in "Read SSMS export" mode, even if one was picked earlier
  return (
    <ToolPage tool="dupe-check" accept=".xlsx,.xlsm,.csv,.pdf"
      intro="Marks every company and contact in a list New, Exists or Review. Reads templates, ZoomInfo exports, callsheets, loader files and PDFs with tables. Never writes to Erecruit."
      params={{ method, entity_rule: entityRule, pdf_company_list: pdfList, write_load_files: loadFiles }}
      exportFile={method === 'export' ? exportFile : null}
      validate={() => method === 'export' && !exportFile ? 'Add the SSMS export file.' : null}>
      {/* the hint text follows the selected method */}
      <Field label="Match against" hint={{
        quicksearch: 'Live Erecruit data through the API. Always current; slower on big lists.',
        sql: 'Read-only SQL snapshot (refreshed noon and midnight PT). Fastest; needs SQL settings in .env.',
        'sql-only': 'Writes a SELECT for SSMS when this PC cannot reach the database.',
        export: 'Finishes a "Make SQL" run from the SSMS grid saved as xlsx/csv.',
      }[method]}>
        <Segmented value={method} onChange={setMethod} options={[
          { value: 'quicksearch', label: 'Live API' }, { value: 'sql', label: 'SQL database' },
          { value: 'sql-only', label: 'Make SQL for SSMS' }, { value: 'export', label: 'Read SSMS export' }]} />
      </Field>
      {method === 'export' && <Field label="SSMS export"><FileDrop file={exportFile} onFile={setExportFile} label="Drop the saved SSMS result grid" /></Field>}
      <Field label="Entity rule">
        <select value={entityRule} onChange={e => setEntityRule(e.target.value)}>
          <option value="auto">Auto - use the Entity / OrgName column</option>
          <option value="outsource">Treat every row as Outsource</option>
          <option value="crewforce">Treat every row as Crewforce</option>
          <option value="any">Ignore entity (a match in either counts)</option>
        </select>
      </Field>
      <Check label="PDF is a plain list of company names" checked={pdfList} onChange={setPdfList} />
      {/* load-ready files are only offered for the SQL-based modes */}
      {(method === 'sql' || method === 'export') &&
        <Check label="Write load-ready files for the New rows" checked={loadFiles} onChange={setLoadFiles} />}
    </ToolPage>
  )
}

/** Load new companies (and their contacts) into Erecruit. Writes when Live. */
export function LoadCompaniesPage() {
  const { meta } = useMode()
  const L = meta?.lookups  // dropdown values from the backend; empty lists until meta loads
  const [industry, setIndustry] = useState<number | ''>('')
  // 322 = "ZoomInfo" source, the usual origin of these lists (same as the backend's DEFAULT_SOURCE_ID)
  const [source, setSource] = useState<number | ''>(322)
  const [tag, setTag] = useState<number | ''>('')
  const [cSource, setCSource] = useState<number | ''>(322)
  const [cType, setCType] = useState<number | ''>('')
  const [precheck, setPrecheck] = useState(true)  // on by default: safer to check for duplicates first
  const [loadReview, setLoadReview] = useState(false)
  return (
    <ToolPage tool="load-companies"
      intro="Creates new companies with phone, website, address, owner and tag, plus the contacts listed under each company. One row per contact; leave the company columns blank on extra contact rows."
      params={{ industry_id: industry, source_id: source, tag_id: tag, contact_source_id: cSource,
        contact_type_id: cType, precheck, load_review: loadReview, qs_entities: QS_ENTITIES }}
      template={<>Columns: CompanyName, Phone, Website, AddressLine1, AddressLine2, City, State, PostalCode, IndustryID, AdSourceID, TagID, Company and Contact Owner, Contact First Name, Contact Last Name, Contact Title, Contact Work Phone, Contact Mobile Phone, Contact Email. Per-row IndustryID / AdSourceID / TagID override the defaults.</>}>
      <div className="form-row">
        <Field label="Industry"><IdSelect value={industry} onChange={setIndustry} options={L?.industries ?? []} placeholder="None (0)" /></Field>
        <Field label="Company source"><IdSelect value={source} onChange={setSource} options={L?.sources ?? []} /></Field>
      </div>
      <div className="form-row">
        <Field label="Company tag"><IdSelect value={tag} onChange={setTag} options={L?.tags ?? []} placeholder="No tag" /></Field>
        <Field label="Contact source"><IdSelect value={cSource} onChange={setCSource} options={L?.sources ?? []} /></Field>
      </div>
      <Field label="Contact type"><IdSelect value={cType} onChange={setCType} options={L?.contact_types ?? []} placeholder="None" /></Field>
      <PrecheckOptions {...{ precheck, setPrecheck, loadReview, setLoadReview }} />
    </ToolPage>
  )
}

/** Add contacts to companies that already exist in Erecruit. Writes when Live. */
export function LoadContactsPage() {
  const { meta } = useMode()
  const L = meta?.lookups
  const [source, setSource] = useState<number | ''>(322)
  const [type, setType] = useState<number | ''>('')
  const [status, setStatus] = useState<number | ''>(3)  // default contact status ID for new contacts
  const [phoneType, setPhoneType] = useState<'work' | 'mobile'>('work')
  const [precheck, setPrecheck] = useState(true)
  const [loadReview, setLoadReview] = useState(false)
  return (
    <ToolPage tool="load-contacts"
      intro="Adds contacts to companies that already exist in Erecruit. One row per company with up to three contacts."
      params={{ source_id: source, type_id: type, status_id: status, phone_type: phoneType, precheck,
        load_review: loadReview, qs_entities: QS_ENTITIES }}
      template={<>Columns: CompanyID, Contact 1 First Name, Contact 1 Last Name, Contact 1 Title, Contact 1 Phone, Contact 1 Email (repeat for 2 and 3), Company and Contact Owner. Optional: Contact N Mobile Phone, Contact N Type, Tags (names or IDs).</>}>
      <div className="form-row">
        <Field label="Contact source"><IdSelect value={source} onChange={setSource} options={L?.sources ?? []} /></Field>
        <Field label="Contact type" hint="A 'Contact N Type' column overrides this"><IdSelect value={type} onChange={setType} options={L?.contact_types ?? []} placeholder="None" /></Field>
      </div>
      <div className="form-row">
        <Field label="Status"><IdSelect value={status} onChange={setStatus} options={L?.contact_statuses ?? []} /></Field>
        <Field label="'Phone' column is a">
          <Segmented value={phoneType} onChange={setPhoneType} options={[{ value: 'work', label: 'Work phone' }, { value: 'mobile', label: 'Mobile' }]} />
        </Field>
      </div>
      <PrecheckOptions {...{ precheck, setPrecheck, loadReview, setLoadReview }} />
    </ToolPage>
  )
}

/** Create positions on existing companies. No options: everything comes from the file. Writes when Live. */
export function LoadPositionsPage() {
  return (
    <ToolPage tool="load-positions"
      intro="Creates positions on existing companies: worksite address, position, owner and facility type. Every lookup is checked first; rows with a missing required lookup are not sent."
      params={{}}
      template={<>Columns: Company ID, Company Name, Position Contact ID, AddressLine1, AddressLine2, City, PostalCode, State, Number of Positions, Position Type, Job Title, Position Description, General Comments, Estimated Start Date, Max Number of Submittals, Position Source, Folder Group, Position Owner, Facility Type.</>}>
      <p className="muted">No options: everything comes from the spreadsheet and the lookup tables in <code>data/lookups</code>.</p>
    </ToolPage>
  )
}

/**
 * Change the primary owner of contacts or companies. Each side (new owner / expected current owner)
 * is either one value for every row or a column in the file. Writes when Live.
 */
export function UpdateOwnersPage() {
  const { meta } = useMode()
  const owners = meta?.lookups.owners ?? []
  const [rtype, setRtype] = useState<'Contact' | 'Company'>('Contact')
  const [toMode, setToMode] = useState<'one' | 'column'>('one')
  const [to, setTo] = useState('')
  const [toColumn, setToColumn] = useState('')
  const [fromMode, setFromMode] = useState<'one' | 'column' | 'any'>('one')
  const [from, setFrom] = useState('')
  const [fromColumn, setFromColumn] = useState('')
  const [alsoCompany, setAlsoCompany] = useState(false)
  const [demote, setDemote] = useState(false)
  // params: send only the field for the chosen mode and blank the other, so a value typed before
  // switching modes can't sneak into the run.
  // validate: the "current owner" is a safety check. In 'one' mode it is required, so skipping it
  // means deliberately picking "Anyone".
  return (
    <ToolPage tool="update-owners"
      intro="Moves the primary owner of contacts or companies. Each record is read first; it only changes if the current owner is the one you expect, and it is read back afterwards. Dry run reports what would change."
      params={{ record_type: rtype, to_owner: toMode === 'one' ? to : '', to_column: toMode === 'column' ? toColumn : '',
        from_owner: fromMode === 'one' ? from : '', from_column: fromMode === 'column' ? fromColumn : '',
        any_owner: fromMode === 'any', also_company: alsoCompany, demote }}
      validate={() => (toMode === 'one' && !to) || (toMode === 'column' && !toColumn) ? 'Choose the new owner.'
        : fromMode === 'one' && !from ? 'Choose the current owner (safety check).' : null}
      template={<>A "Contact ID" (or "Company ID") column - a Search Contacts export works as-is.</>}>
      {/* suggestions for the owner inputs below (list="owners"); free text is still allowed */}
      <datalist id="owners">{owners.map(o => <option key={o} value={o} />)}</datalist>
      <Field label="Records in the file">
        <Segmented value={rtype} onChange={setRtype} options={[{ value: 'Contact', label: 'Contacts' }, { value: 'Company', label: 'Companies' }]} />
      </Field>
      <Field label="New owner">
        <Segmented value={toMode} onChange={setToMode} options={[{ value: 'one', label: 'One owner' }, { value: 'column', label: 'From a column' }]} />
        {toMode === 'one' ? <input list="owners" value={to} onChange={e => setTo(e.target.value)} placeholder="Owner name or Recruiter ID" />
          : <input value={toColumn} onChange={e => setToColumn(e.target.value)} placeholder="Column name, e.g. New Owner" />}
      </Field>
      <Field label="Only change records currently owned by" hint="Safety check - records owned by someone else are skipped">
        <Segmented value={fromMode} onChange={setFromMode} options={[{ value: 'one', label: 'This owner' }, { value: 'column', label: 'Per-row column' }, { value: 'any', label: 'Anyone' }]} />
        {fromMode === 'one' && <input list="owners" value={from} onChange={e => setFrom(e.target.value)} placeholder="Current owner" />}
        {fromMode === 'column' && <input value={fromColumn} onChange={e => setFromColumn(e.target.value)} placeholder="Column name" />}
      </Field>
      {rtype === 'Contact' && <Check label="Also move each contact's company to the new owner" checked={alsoCompany} onChange={setAlsoCompany} />}
      <Check label="Keep the old owner as an additional owner" checked={demote} onChange={setDemote} />
    </ToolPage>
  )
}

/** Set Status / Type / Source on existing contacts; fields left on "Leave as is" are not touched. Writes when Live. */
export function UpdateContactFieldsPage() {
  const { meta } = useMode()
  const L = meta?.lookups
  const [status, setStatus] = useState<number | ''>('')
  const [type, setType] = useState<number | ''>('')
  const [source, setSource] = useState<number | ''>('')
  const [onlyIf, setOnlyIf] = useState<number | ''>('')
  return (
    <ToolPage tool="update-contact-fields"
      intro="Sets Status, Type and/or Source on existing contacts. Every contact is read back; the run stops if anything else on the record changed."
      params={{ status_id: status, type_id: type, source_id: source, only_if_status: onlyIf }}
      validate={() => status === '' && type === '' && source === '' ? 'Choose at least one field to change.' : null}
      template={<>A "Contact ID" column (an add-contacts run log works). An optional "Entity" column (Outsource / Crewforce) sends each contact to its own site.</>}>
      <div className="form-row">
        <Field label="Set type"><IdSelect value={type} onChange={setType} options={L?.contact_types ?? []} placeholder="Leave as is" /></Field>
        <Field label="Set source"><IdSelect value={source} onChange={setSource} options={L?.sources ?? []} placeholder="Leave as is" /></Field>
      </div>
      <div className="form-row">
        <Field label="Set status" hint="Known Erecruit bug: the API ignores status changes. The read-back will show it.">
          <IdSelect value={status} onChange={setStatus} options={L?.contact_statuses ?? []} placeholder="Leave as is" /></Field>
        <Field label="Only if current status is"><IdSelect value={onlyIf} onChange={setOnlyIf} options={L?.contact_statuses ?? []} placeholder="Any" /></Field>
      </div>
    </ToolPage>
  )
}

/** Validate addresses with Google (+ USPS CASS). Read-only for Erecruit, but each request is billed by Google. */
export function ValidateAddressesPage() {
  const [noCass, setNoCass] = useState(false)
  return (
    <ToolPage tool="validate-addresses"
      intro="Checks each address with Google Address Validation and USPS CASS. TRUE only when the address is complete, matched to building/unit level and deliverable. Billed per request by Google; duplicates are sent once."
      params={{ no_cass: noCass }}
      template={<>Columns: Record Type, Record ID, Address Line 1, Address Line 2, City, State, Zip Code (names matched loosely), optional Candidate Owner / Position Owner.</>}>
      <Check label="Skip the USPS (CASS) check" checked={noCass} onChange={setNoCass} />
    </ToolPage>
  )
}
