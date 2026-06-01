declare module '@cubone/react-file-manager' {
  import * as React from 'react'

  export interface CuboneFile {
    name: string
    isDirectory: boolean
    path: string
    size?: number
    updatedAt?: string
  }

  export interface FileUploadConfig {
    url: string
    method?: 'POST' | 'PUT'
    headers?: Record<string, string>
    withCredentials?: boolean
  }

  export interface FileManagerPermissions {
    create?: boolean
    upload?: boolean
    move?: boolean
    copy?: boolean
    rename?: boolean
    download?: boolean
    delete?: boolean
  }

  export interface FileManagerProps {
    files: CuboneFile[]
    isLoading?: boolean
    fileUploadConfig?: FileUploadConfig
    onFileUploading?: (
      file: CuboneFile,
      parentFolder: CuboneFile | null,
    ) => Record<string, unknown>
    onFileUploaded?: (response: unknown) => void
    onCreateFolder?: (name: string, parentFolder: CuboneFile | null) => void
    onRename?: (file: CuboneFile, newName: string) => void
    onDelete?: (files: CuboneFile[]) => void
    onDownload?: (files: CuboneFile[]) => void
    onCopy?: (files: CuboneFile[]) => void
    onCut?: (files: CuboneFile[]) => void
    onPaste?: (
      sources: CuboneFile[],
      destination: CuboneFile,
      operationType: 'copy' | 'move',
    ) => void
    onFileOpen?: (file: CuboneFile) => void
    onFolderChange?: (path: string) => void
    onRefresh?: () => void
    onSelectionChange?: (files: CuboneFile[]) => void
    onLayoutChange?: (layout: 'list' | 'grid') => void
    onError?: (
      error: { type: string; message: string },
      file?: CuboneFile,
    ) => void
    enableFilePreview?: boolean
    filePreviewPath?: string
    filePreviewComponent?: (file: CuboneFile) => React.ReactNode
    initialPath?: string
    layout?: 'list' | 'grid'
    language?: string
    height?: string | number
    width?: string | number
    fontFamily?: string
    primaryColor?: string
    maxFileSize?: number
    acceptedFileTypes?: string
    permissions?: FileManagerPermissions
    collapsibleNav?: boolean
    defaultNavExpanded?: boolean
    className?: string
    style?: React.CSSProperties
  }

  export const FileManager: React.FC<FileManagerProps>
}

declare module '@cubone/react-file-manager/dist/style.css'
