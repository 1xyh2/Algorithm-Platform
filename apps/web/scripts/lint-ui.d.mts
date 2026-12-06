export declare const WEB_ROOT: string;
export declare const SCAN_TARGETS: string[];

export declare function collectTsxFiles(targetPath: string): string[];
export declare function isTechnicalAttr(attrName: string): boolean;
export declare function isDisallowedEnglishPhrase(rawText: string): boolean;
export declare function lintSourceText(content: string, filePath?: string): string[];
export declare function lintFile(filePath: string): string[];
