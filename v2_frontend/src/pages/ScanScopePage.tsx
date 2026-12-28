import { useEffect, useState } from 'react';
import axios from 'axios';
import { API_BASE } from '../apiConfig';

interface ScanScopePageProps { token: string; }

interface ScopeRow {
    id: number;
    ds_kind: string;
    file_set_type: string;
    container_name: string;
    sub_container_name: string;
    updated_at: string | null;
    updated_by: string | null;
}

function errMsg(e: unknown): string {
    if (axios.isAxiosError(e)) return String((e.response?.data as { detail?: string })?.detail ?? e.message);
    return String(e);
}

const labelFor = (ds: string) => (ds === 's3' ? 'S3 bucket' : ds === 'smb' ? 'SMB share' : ds);

const ScanScopePage = ({ token }: ScanScopePageProps) => {
    const [rows, setRows] = useState<ScopeRow[]>([]);
    const [editId, setEditId] = useState<number | null>(null);
    const [draftContainer, setDraftContainer] = useState('');
    const [draftSub, setDraftSub] = useState('');
    const [error, setError] = useState<string | null>(null);
    const [notice, setNotice] = useState<string | null>(null);
    const [loading, setLoading] = useState(true);

    const authConfig = { headers: { Authorization: `Bearer ${token}` } };

    const load = async () => {
        setLoading(true);
        try {
            const res = await axios.get<ScopeRow[]>(`${API_BASE}/api/scan-scope`, authConfig);
            setRows(res.data);
            setError(null);
        } catch (e) {
            setError(errMsg(e));
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => { load(); }, []);

    const startEdit = (r: ScopeRow) => {
        setEditId(r.id);
        setDraftContainer(r.container_name);
        setDraftSub(r.sub_container_name);
        setNotice(null);
        setError(null);
    };

    const save = async (id: number) => {
        try {
            await axios.put(`${API_BASE}/api/scan-scope/${id}`,
                { container_name: draftContainer, sub_container_name: draftSub }, authConfig);
            setEditId(null);
            setNotice('Saved. The new value applies to DS created from the next run step. Existing DS are not changed.');
            await load();
        } catch (e) {
            setError(errMsg(e));
        }
    };

    return (
        <div className="main-content" style={{ padding: '1.5rem' }}>
            <h2>Scan Scope</h2>
            <p style={{ maxWidth: 800 }}>
                Bucket or share and folder that each S3 / SMB file set scans. These values apply only to
                <b> newly created</b> data sources. Existing data sources in BigID keep their current scope.
            </p>
            {error && <div style={{ color: '#b00020', margin: '0.5rem 0' }}>{error}</div>}
            {notice && <div style={{ color: '#1b5e20', margin: '0.5rem 0' }}>{notice}</div>}
            {loading ? (
                <div>Loading…</div>
            ) : (
                <table style={{ borderCollapse: 'collapse', width: '100%' }}>
                    <thead>
                        <tr>
                            <th style={{ textAlign: 'left', padding: 6 }}>Connector</th>
                            <th style={{ textAlign: 'left', padding: 6 }}>File set</th>
                            <th style={{ textAlign: 'left', padding: 6 }}>Bucket / share</th>
                            <th style={{ textAlign: 'left', padding: 6 }}>Folder</th>
                            <th style={{ textAlign: 'left', padding: 6 }}>Updated</th>
                            <th style={{ padding: 6 }}></th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows.map((r) => (
                            <tr key={r.id} style={{ borderTop: '1px solid #ddd' }}>
                                <td style={{ padding: 6 }}>{labelFor(r.ds_kind)}</td>
                                <td style={{ padding: 6 }}>{r.file_set_type}</td>
                                {editId === r.id ? (
                                    <>
                                        <td style={{ padding: 6 }}>
                                            <input value={draftContainer} onChange={(e) => setDraftContainer(e.target.value)} style={{ width: '100%' }} />
                                        </td>
                                        <td style={{ padding: 6 }}>
                                            <input value={draftSub} onChange={(e) => setDraftSub(e.target.value)} style={{ width: '100%' }} />
                                        </td>
                                        <td style={{ padding: 6 }}>{r.updated_by ?? ''}</td>
                                        <td style={{ padding: 6, whiteSpace: 'nowrap' }}>
                                            <button onClick={() => save(r.id)} disabled={!draftContainer.trim() || !draftSub.trim()}>Save</button>{' '}
                                            <button onClick={() => setEditId(null)}>Cancel</button>
                                        </td>
                                    </>
                                ) : (
                                    <>
                                        <td style={{ padding: 6 }}>{r.container_name}</td>
                                        <td style={{ padding: 6 }}>{r.sub_container_name}</td>
                                        <td style={{ padding: 6 }}>{r.updated_at ? `${r.updated_at}${r.updated_by ? ' by ' + r.updated_by : ''}` : ''}</td>
                                        <td style={{ padding: 6 }}><button onClick={() => startEdit(r)}>Edit</button></td>
                                    </>
                                )}
                            </tr>
                        ))}
                    </tbody>
                </table>
            )}
        </div>
    );
};

export default ScanScopePage;
