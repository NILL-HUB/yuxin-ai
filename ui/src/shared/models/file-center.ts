/** 用户文件中心（虚拟目录树）类型定义。 */

export interface FileCenterKnowledgeReference {
  document_id: string
  document_name: string
  knowledge_base_id: string
  knowledge_base_name: string
  knowledge_base_created_from?: string
  source_type?: string
}

export interface FileCenterEntry {
  id: string
  parent_id: string | null
  name: string
  is_folder: boolean
  upload_file_id: string | null
  /** 首次编辑时留存的原始快照（upload_file_id）；未编辑过为 null */
  original_upload_file_id?: string | null
  source: string
  origin: string | null
  /** 文件的后端访问 URL（目录为 null） */
  url: string | null
  /** 文件大小（字节；目录为 null） */
  size?: number | null
  /** 入树时间（ISO 字符串） */
  created_at?: string | null
  /** 引用该物理文件的知识库文档 */
  knowledge_references?: FileCenterKnowledgeReference[]
  /** 是否已被「我的资产」收录 */
  in_my_assets?: boolean
}

export interface FileCenterChildren {
  items: FileCenterEntry[]
  parent_id: string | null
}

/** 「全部文件」统一资产视图条目（整理记录或未入树的知识库素材） */
export interface FileCenterAllFile {
  entry_id: string | null
  upload_file_id: string | null
  name: string
  source: string
  origin: string | null
  organized: boolean
  /** 只读条目（来自知识库、未在文件中心整理） */
  read_only?: boolean
  /** 引用该物理文件的知识库文档 */
  knowledge_references?: FileCenterKnowledgeReference[]
  /** 是否已被「我的资产」收录 */
  in_my_assets?: boolean
  /** 文件的后端访问 URL */
  url: string | null
  /** 文件大小（字节） */
  size?: number | null
  /** 入树时间（ISO 字符串） */
  created_at?: string | null
  /** 虚拟知识来源条目对应的文档与知识库 */
  document_id?: string | null
  knowledge_base_id?: string | null
}

export interface FileCenterAllFilesPage {
  items: FileCenterAllFile[]
  total: number
  page: number
  page_size: number
  total_pages: number
  total_record: number
}

export interface FileCenterKnowledgeOption {
  id: string
  name: string
  base_type: string
  has_file: boolean
  document_id: string | null
}

export interface FileCenterKnowledgeOptions {
  entry_id: string
  upload_file_id: string
  name: string
  knowledge_bases: FileCenterKnowledgeOption[]
}

export interface FileCenterAddToKnowledgeResult {
  created: boolean
  already_exists: boolean
  document_id: string
  knowledge_base_id: string
  knowledge_base_name: string
  partition_id?: string | null
}
