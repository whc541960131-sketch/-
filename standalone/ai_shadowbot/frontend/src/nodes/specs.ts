// ai-shadowbot 工作流节点规格定义
// 字段约定参考 Alpha Node node_defs/*.json：
//   - kind: 节点种类（注册为 vue-flow shadow 节点 'ai/<kind>'）
//   - node_type: 后端 NodeType（start/end/atomic/condition/loop/wait）
//   - 原子动作(atomic) 的 params 含 atomic_action 字段，由 converter 自动注入
//   - widget 顺序即序列化顺序，converter 按 index 映射回 params

export type WidgetType = 'number' | 'text' | 'combo' | 'toggle' | 'textarea'

export interface WidgetSpec {
  name: string
  type: WidgetType
  default: any
  options?: string[]
}

export interface NodeSpec {
  kind: string
  category: string
  label: string
  node_type: string
  inputs: string[]
  outputs: string[]
  widgets: WidgetSpec[]
}

export const NODE_SPECS: NodeSpec[] = [
  { kind: 'start', category: '控制', label: '开始', node_type: 'start', inputs: [], outputs: [''], widgets: [] },
  { kind: 'end', category: '控制', label: '结束', node_type: 'end', inputs: [''], outputs: [], widgets: [] },
  { kind: 'wait', category: '系统', label: '等待', node_type: 'wait', inputs: [''], outputs: [''], widgets: [{ name: 'seconds', type: 'number', default: 1.0 }] },
  { kind: 'click', category: '鼠标', label: '点击', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'x', type: 'number', default: 0 }, { name: 'y', type: 'number', default: 0 }] },
  { kind: 'double_click', category: '鼠标', label: '双击', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'x', type: 'number', default: 0 }, { name: 'y', type: 'number', default: 0 }] },
  { kind: 'right_click', category: '鼠标', label: '右键单击', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'x', type: 'number', default: 0 }, { name: 'y', type: 'number', default: 0 }] },
  { kind: 'scroll', category: '鼠标', label: '滚动', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'dx', type: 'number', default: 0 }, { name: 'dy', type: 'number', default: 0 }] },
  { kind: 'type_text', category: '键盘', label: '输入文本', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'text', type: 'text', default: '' }] },
  { kind: 'key_press', category: '键盘', label: '按键', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'key', type: 'text', default: 'enter' }] },
  { kind: 'open_app', category: '应用', label: '打开应用', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'name', type: 'text', default: '' }] },
  { kind: 'screenshot', category: '系统', label: '截图', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [] },
  { kind: 'condition', category: '控制', label: '条件判断', node_type: 'condition', inputs: [''], outputs: ['true', 'false'], widgets: [{ name: 'expression', type: 'text', default: '' }] },
  { kind: 'loop', category: '控制', label: '循环', node_type: 'loop', inputs: [''], outputs: [''], widgets: [{ name: 'loop_type', type: 'combo', default: 0, options: ['while', 'for', 'foreach'] }, { name: 'condition', type: 'text', default: '' }, { name: 'max_iterations', type: 'number', default: 100 }] },
  // === 浏览器节点 ===
  { kind: 'browser_navigate', category: '浏览器', label: '打开网页', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'url', type: 'text', default: '' }] },
  { kind: 'browser_click', category: '浏览器', label: '点击元素', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'x', type: 'number', default: 0 }, { name: 'y', type: 'number', default: 0 }] },
  { kind: 'browser_type', category: '浏览器', label: '输入文本', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'text', type: 'text', default: '' }] },
  { kind: 'browser_screenshot', category: '浏览器', label: '网页截图', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [] },
  { kind: 'browser_wait', category: '浏览器', label: '等待', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'seconds', type: 'number', default: 1.0 }] },
  { kind: 'browser_scroll', category: '浏览器', label: '滚动页面', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'dx', type: 'number', default: 0 }, { name: 'dy', type: 'number', default: 0 }] },
  // === Excel 节点 ===
  { kind: 'excel_read', category: 'Excel', label: '读取Excel/CSV', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }, { name: 'column', type: 'text', default: '' }, { name: 'value', type: 'text', default: '' }] },
  { kind: 'excel_write', category: 'Excel', label: '写入Excel/CSV', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }, { name: 'sheet', type: 'text', default: 'Sheet1' }] },
  // === 网络节点 ===
  { kind: 'http_request', category: '网络', label: 'HTTP请求', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'method', type: 'combo', default: 'GET', options: ['GET', 'POST', 'PUT', 'DELETE'] }, { name: 'url', type: 'text', default: '' }] },
  { kind: 'http_get', category: '网络', label: 'GET请求', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'url', type: 'text', default: '' }] },
  { kind: 'http_post', category: '网络', label: 'POST请求', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'url', type: 'text', default: '' }, { name: 'body', type: 'text', default: '' }] },
  { kind: 'http_put', category: '网络', label: 'PUT请求', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'url', type: 'text', default: '' }, { name: 'body', type: 'text', default: '' }] },
  { kind: 'http_delete', category: '网络', label: 'DELETE请求', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'url', type: 'text', default: '' }] },
  // === 文件节点 ===
  { kind: 'fs_read', category: '文件', label: '读取文件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  { kind: 'fs_write', category: '文件', label: '写入文件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }, { name: 'content', type: 'text', default: '' }] },
  { kind: 'fs_delete', category: '文件', label: '删除文件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  { kind: 'fs_list', category: '文件', label: '列出目录', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  { kind: 'fs_exists', category: '文件', label: '检查是否存在', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  // === 浏览器 DOM 级（F015.3 / F035） ===
  { kind: 'browser_extract_text', category: '浏览器', label: '提取文本', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '' }] },
  { kind: 'browser_dom_click', category: '浏览器', label: 'DOM点击', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '' }, { name: 'selector_type', type: 'combo', default: 'css', options: ['css', 'xpath'] }, { name: 'url', type: 'text', default: '' }] },
  { kind: 'browser_dom_fill', category: '浏览器', label: 'DOM填充', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '' }, { name: 'value', type: 'text', default: '' }, { name: 'selector_type', type: 'combo', default: 'css', options: ['css', 'xpath'] }, { name: 'url', type: 'text', default: '' }] },
  { kind: 'browser_dom_extract', category: '浏览器', label: 'DOM提取', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '' }, { name: 'selector_type', type: 'combo', default: 'css', options: ['css', 'xpath'] }, { name: 'url', type: 'text', default: '' }] },
  // === 文件高级操作（F019 扩展） ===
  { kind: 'fs_append', category: '文件', label: '追加文件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }, { name: 'content', type: 'text', default: '' }] },
  { kind: 'fs_copy', category: '文件', label: '复制文件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'src', type: 'text', default: '' }, { name: 'dst', type: 'text', default: '' }] },
  { kind: 'fs_move', category: '文件', label: '移动文件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'src', type: 'text', default: '' }, { name: 'dst', type: 'text', default: '' }] },
  { kind: 'fs_mkdir', category: '文件', label: '创建目录', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  { kind: 'fs_info', category: '文件', label: '文件信息', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  // === 元素级 UI 自动化（F027） ===
  { kind: 'ui_click_element', category: '界面', label: '点击元素', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '{}' }, { name: 'button', type: 'combo', default: 'click', options: ['click', 'double', 'right'] }] },
  { kind: 'ui_set_text', category: '界面', label: '设置文本', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '{}' }, { name: 'text', type: 'text', default: '' }] },
  { kind: 'ui_get_text', category: '界面', label: '读取文本', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '{}' }] },
  { kind: 'ui_wait_element', category: '界面', label: '等待元素', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'selector', type: 'text', default: '{}' }, { name: 'state', type: 'combo', default: 'present', options: ['present', 'absent'] }, { name: 'timeout', type: 'number', default: 10 }] },
  // === 窗口管理（F028） ===
  { kind: 'ui_activate_window', category: '界面', label: '激活窗口', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'window', type: 'text', default: '' }] },
  { kind: 'ui_minimize_window', category: '界面', label: '最小化窗口', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'window', type: 'text', default: '' }] },
  { kind: 'ui_maximize_window', category: '界面', label: '最大化窗口', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'window', type: 'text', default: '' }] },
  { kind: 'ui_close_window', category: '界面', label: '关闭窗口', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'window', type: 'text', default: '' }] },
  { kind: 'ui_list_windows', category: '界面', label: '列出窗口', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [] },
  { kind: 'ui_wait_window', category: '界面', label: '等待窗口', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'window', type: 'text', default: '' }, { name: 'state', type: 'combo', default: 'present', options: ['present', 'absent'] }, { name: 'timeout', type: 'number', default: 10 }] },
  // === 模板匹配（F029） ===
  { kind: 'ui_template_match', category: '界面', label: '模板匹配', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'template', type: 'text', default: '' }, { name: 'threshold', type: 'number', default: 0.8 }] },
  { kind: 'ui_pick', category: '界面', label: '元素拾取', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'x', type: 'number', default: 0 }, { name: 'y', type: 'number', default: 0 }] },
  // === 剪贴板 / 对话框 / 通知（F032） ===
  { kind: 'clipboard_read', category: '系统', label: '读剪贴板', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [] },
  { kind: 'clipboard_write', category: '系统', label: '写剪贴板', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'text', type: 'text', default: '' }] },
  { kind: 'msgbox', category: '系统', label: '消息框', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'title', type: 'text', default: '' }, { name: 'message', type: 'text', default: '' }, { name: 'buttons', type: 'combo', default: 'ok', options: ['ok', 'yesno', 'okcancel'] }] },
  { kind: 'input_dialog', category: '系统', label: '输入对话框', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'title', type: 'text', default: '' }, { name: 'prompt', type: 'text', default: '' }, { name: 'default', type: 'text', default: '' }] },
  { kind: 'notify', category: '系统', label: '系统通知', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'title', type: 'text', default: '' }, { name: 'message', type: 'text', default: '' }, { name: 'timeout', type: 'number', default: 5 }] },
  // === 子流程（F033） ===
  { kind: 'subflow', category: '控制', label: '子流程', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'workflow_id', type: 'text', default: '' }, { name: 'inputs', type: 'text', default: '{}' }, { name: 'outputs', type: 'text', default: '{}' }, { name: 'max_depth', type: 'number', default: 3 }] },
  // === 办公节点包（F036） ===
  { kind: 'word_read', category: '办公', label: '读Word', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  { kind: 'word_write', category: '办公', label: '写Word', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }, { name: 'content', type: 'text', default: '' }] },
  { kind: 'pdf_read', category: '办公', label: '读PDF', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'path', type: 'text', default: '' }] },
  { kind: 'mail_send', category: '办公', label: '发邮件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'to', type: 'text', default: '' }, { name: 'subject', type: 'text', default: '' }, { name: 'body', type: 'text', default: '' }, { name: 'smtp_server', type: 'text', default: '' }, { name: 'smtp_user', type: 'text', default: '' }, { name: 'smtp_password', type: 'text', default: '' }, { name: 'smtp_port', type: 'number', default: 465 }] },
  { kind: 'mail_read', category: '办公', label: '读邮件', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'imap_server', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'mailbox', type: 'text', default: 'INBOX' }] },
  // === 本地 OCR（F037） ===
  { kind: 'ocr_read', category: '系统', label: 'OCR识别', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'image_path', type: 'text', default: '' }, { name: 'image_b64', type: 'text', default: '' }, { name: 'language', type: 'text', default: 'ch' }, { name: 'region', type: 'text', default: '' }] },
  // === 数据库（F038） ===
  { kind: 'db_query', category: '数据', label: '数据库查询', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'dialect', type: 'combo', default: 'sqlite', options: ['sqlite', 'mysql', 'postgres'] }, { name: 'path', type: 'text', default: '' }, { name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'database', type: 'text', default: '' }, { name: 'sql', type: 'text', default: '' }] },
  { kind: 'db_execute', category: '数据', label: '数据库写操作', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'dialect', type: 'combo', default: 'sqlite', options: ['sqlite', 'mysql', 'postgres'] }, { name: 'path', type: 'text', default: '' }, { name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'database', type: 'text', default: '' }, { name: 'sql', type: 'text', default: '' }] },
  { kind: 'db_insert', category: '数据', label: '数据库插入', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'dialect', type: 'combo', default: 'sqlite', options: ['sqlite', 'mysql', 'postgres'] }, { name: 'path', type: 'text', default: '' }, { name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'database', type: 'text', default: '' }, { name: 'table', type: 'text', default: '' }, { name: 'rows', type: 'text', default: '[]' }] },
  { kind: 'db_transaction', category: '数据', label: '数据库事务', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'dialect', type: 'combo', default: 'sqlite', options: ['sqlite', 'mysql', 'postgres'] }, { name: 'path', type: 'text', default: '' }, { name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'database', type: 'text', default: '' }, { name: 'statements', type: 'text', default: '[]' }] },
  // === FTP / SFTP（F039） ===
  { kind: 'ftp_upload', category: '网络', label: 'FTP上传', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'local_path', type: 'text', default: '' }, { name: 'remote_path', type: 'text', default: '' }] },
  { kind: 'ftp_download', category: '网络', label: 'FTP下载', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'local_path', type: 'text', default: '' }, { name: 'remote_path', type: 'text', default: '' }] },
  { kind: 'ftp_list', category: '网络', label: 'FTP列目录', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'remote_dir', type: 'text', default: '/' }] },
  { kind: 'sftp_upload', category: '网络', label: 'SFTP上传', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'local_path', type: 'text', default: '' }, { name: 'remote_path', type: 'text', default: '' }] },
  { kind: 'sftp_download', category: '网络', label: 'SFTP下载', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'local_path', type: 'text', default: '' }, { name: 'remote_path', type: 'text', default: '' }] },
  { kind: 'ssh_run', category: '网络', label: 'SSH执行命令', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'command', type: 'text', default: '' }] },
  { kind: 'ssh_upload', category: '网络', label: 'SSH上传', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'local_path', type: 'text', default: '' }, { name: 'remote_path', type: 'text', default: '' }] },
  { kind: 'ssh_download', category: '网络', label: 'SSH下载', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }, { name: 'password', type: 'text', default: '' }, { name: 'local_path', type: 'text', default: '' }, { name: 'remote_path', type: 'text', default: '' }] },
  // === 手机自动化 / ADB（F040） ===
  { kind: 'adb_collect_market', category: '手机', label: '采集品牌箱包', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'brand', type: 'text', default: '爱马仕' }, { name: 'device', type: 'text', default: '' }, { name: 'count', type: 'number', default: 1 }, { name: 'output', type: 'text', default: 'market-captures' }] },
  { kind: 'adb_tap', category: '手机', label: 'ADB点击', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'device', type: 'text', default: '' }, { name: 'x', type: 'number', default: 0 }, { name: 'y', type: 'number', default: 0 }] },
  { kind: 'adb_input_text', category: '手机', label: 'ADB输入文本', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'device', type: 'text', default: '' }, { name: 'text', type: 'text', default: '' }] },
  { kind: 'adb_swipe', category: '手机', label: 'ADB滑动', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'device', type: 'text', default: '' }, { name: 'x1', type: 'number', default: 0 }, { name: 'y1', type: 'number', default: 0 }, { name: 'x2', type: 'number', default: 0 }, { name: 'y2', type: 'number', default: 0 }, { name: 'duration', type: 'number', default: 300 }] },
  { kind: 'adb_screenshot', category: '手机', label: 'ADB截图', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'device', type: 'text', default: '' }, { name: 'path', type: 'text', default: '' }] },
  { kind: 'adb_install', category: '手机', label: 'ADB安装', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'device', type: 'text', default: '' }, { name: 'apk_path', type: 'text', default: '' }] },
  { kind: 'adb_launch', category: '手机', label: 'ADB启动App', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'device', type: 'text', default: '' }, { name: 'package', type: 'text', default: '' }, { name: 'activity', type: 'text', default: '' }] },
  // === 远程桌面 / RDP（F041） ===
  { kind: 'rdp_connect', category: '系统', label: '远程桌面', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'host', type: 'text', default: '' }, { name: 'user', type: 'text', default: '' }] },
  // === AI 智能元素定位（GW1.3） ===
  { kind: 'ai_locate', category: 'AI', label: 'AI元素定位', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'desc', type: 'text', default: '' }, { name: 'method', type: 'combo', default: 'auto', options: ['uia', 'vision', 'auto'] }, { name: 'screenshot_b64', type: 'text', default: '' }] },
  // === 数据与时间工具（GW5） ===
  { kind: 'get_time', category: '系统', label: '获取时间', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'format', type: 'text', default: '%Y-%m-%d %H:%M:%S' }] },
  { kind: 'get_date', category: '系统', label: '获取日期', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'format', type: 'text', default: '%Y-%m-%d' }] },
  { kind: 'is_workday', category: '系统', label: '判断工作日', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'date', type: 'text', default: '' }] },
  { kind: 'log_print', category: '系统', label: '打印日志', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'level', type: 'combo', default: 'info', options: ['info', 'warn', 'error'] }, { name: 'message', type: 'text', default: '' }] },
  // === 数据工具集（GW5.3） ===
  { kind: 'json_parse', category: '数据', label: 'JSON解析', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'text', type: 'text', default: '' }] },
  { kind: 'json_dump', category: '数据', label: 'JSON序列化', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'value', type: 'text', default: '{}' }, { name: 'pretty', type: 'toggle', default: false }] },
  { kind: 'regex_match', category: '数据', label: '正则匹配', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'pattern', type: 'text', default: '' }, { name: 'text', type: 'text', default: '' }, { name: 'group', type: 'number', default: 0 }] },
  { kind: 'regex_replace', category: '数据', label: '正则替换', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'pattern', type: 'text', default: '' }, { name: 'replacement', type: 'text', default: '' }, { name: 'text', type: 'text', default: '' }] },
  { kind: 'base64_encode', category: '数据', label: 'Base64编码', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'text', type: 'text', default: '' }] },
  { kind: 'base64_decode', category: '数据', label: 'Base64解码', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'text', type: 'text', default: '' }] },
  { kind: 'zip_archive', category: '数据', label: '打包Zip', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'source', type: 'text', default: '' }, { name: 'output', type: 'text', default: '' }] },
  { kind: 'zip_extract', category: '数据', label: '解压Zip', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'archive', type: 'text', default: '' }, { name: 'output_dir', type: 'text', default: '' }] },
  // === 数据抓取（GW6.1） ===
  { kind: 'web_scrape', category: '浏览器', label: '数据抓取', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'url', type: 'text', default: '' }, { name: 'selector', type: 'text', default: '' }, { name: 'type', type: 'combo', default: 'list', options: ['table', 'list', 'custom'] }, { name: 'limit', type: 'number', default: 100 }] },
  // === AI 大语言模型（GW6.2） ===
  { kind: 'ai_call', category: 'AI', label: 'AI大模型', node_type: 'atomic', inputs: [''], outputs: [''], widgets: [{ name: 'model', type: 'text', default: '' }, { name: 'prompt', type: 'textarea', default: '' }, { name: 'system', type: 'textarea', default: '' }, { name: 'temperature', type: 'number', default: 0.7 }, { name: 'max_tokens', type: 'number', default: 2000 }] },
]

export const SPEC_BY_KIND: Record<string, NodeSpec> = Object.fromEntries(
  NODE_SPECS.map((s) => [s.kind, s]),
)
