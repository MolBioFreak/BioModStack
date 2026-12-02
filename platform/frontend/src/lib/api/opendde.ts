import { api } from './http';
import type { OpenDDEBond, OpenDDEComponent } from '../../features/opendde/chemistryModel/types';

export interface StructureToOpenDDEJsonRequest {
    file_path: string;
    altloc?: string;
    assembly_id?: string | null;
    include_discont_poly_poly_bonds?: boolean;
    sample_name?: string | null;
}

export interface StructureToOpenDDEJsonResponse {
    name: string;
    source_path: string;
    altloc: string;
    assembly_id: string | null;
    include_discont_poly_poly_bonds: boolean;
    entity_count: number;
    covalent_bond_count: number;
    complex_components: OpenDDEComponent[];
    covalent_bonds: OpenDDEBond[];
    native_json: Record<string, unknown>;
}

export const convertStructureToOpenDDEJson = async (
    request: StructureToOpenDDEJsonRequest,
): Promise<StructureToOpenDDEJsonResponse> => {
    const { data } = await api.post<StructureToOpenDDEJsonResponse>('/api/opendde/structure-to-json', request);
    return data;
};
