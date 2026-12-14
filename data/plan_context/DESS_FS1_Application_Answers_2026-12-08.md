# DESS FS1 2027-28 申请表 · 照抄版（Oud Metha）

入口：https://dess.sch.ae/admissions/application-forms/oud-metha-foundation-stage-application-form
校区：**Oud Metha** · 年级：**FS1** · 入学：**2027 年 9 月（First Term）**

---

## 第 1 步：家长（UAE 签证担保人）

| 字段 | 填 |
|---|---|
| Title | Mr |
| Forename | Bo |
| Surname | Hai |
| Relation to Child | Father |
| E-mail Address | bo.hai@foxmail.com |
| Mobile Number | +86 1802875**** |
| Home Telephone / Work Telephone | 留空 |
| Profession | Human Resource Manager |
| Country of Residence | Turkey |
| UAE Employer Name & PO Box Number | Huawei Technology, PO Box 1234 |
| Residential Address | Avrupa Umraniye, Block 1, Room 211 |
| Residential Address (Continued) | 留空 |
| Town | Istanbul |
| County | 留空（英国郡，不适用） |
| Postcode | 34700 |

## 第 2 步：第二家长

点 **Add Second Parent/Guardian Details**

| 字段 | 填 |
|---|---|
| Title | Mrs |
| Forename | Xiaolian |
| Surname | Ma |
| Relation to Child | Mother |
| E-mail Address | mayilian325@gmail.com |
| Mobile Number | +86 1802875**** |
| Country of Residence | Turkey |
| Profession | Full Time Mother |
| Address | 下拉选 "Huawei Technology, PO Box 1234, Istanbul"（自动引用第一家长地址） |

填完点 **Save**。

## 第 3 步：孩子

| 字段 | 填 |
|---|---|
| Title | Mr |
| Forename (as per passport) | Chengze |
| Preferred Name | Musa |
| Middle Name(s) | 留空 |
| Surname (as per passport) | Hai |
| Date of Birth | 20/07/2024 |
| Gender | Male |
| Religion | **Not provided by parents** |
| Country of Birth | **United Kingdom** |
| Nationality (as per UAE Visa) | **Chinese** |
| Father Nationality | Chinese |
| Mother Nationality | Chinese |
| Child's Emirates ID | 留空（未办） |
| Area of Residence | Dubai Creek Harbour |
| First Language | **Mandarine**（系统里就用这个拼写） |
| Fluency in English | **Semi** |
| Additional English Language Information | Chengze speaks Mandarin at home and understands basic English instructions (colours, numbers and simple commands). English exposure comes from short daily activities. No additional English support is currently in place. |
| Fluency in Arabic | No |
| Fluency in French | No |
| Current School Name | N/A - has not attended a school or nursery yet |
| Current Year/Grade | N/A |
| Curriculum | Other |
| School Year on Entry | **2027** |
| DESS Campus Preference | **Oud Metha** |
| Year on Entry | **O - Foundation Stage 1 (O-FS1)** |
| Term on Entry | **First** |
| Sibling - Application | No |
| Sibling (attending DESS) | No |
| Sibling Name(s) | 留空 |

**SEN / 医疗（全部必填）**

| 字段 | 填 |
|---|---|
| Registered with inclusion/SEN needs | N/A |
| Individual Education/Learning Plan | N/A |
| Extra Teaching Support | N/A |
| Referred to Ed Psych / OT / Speech Therapist | N/A |
| Exclusion from School | N/A |
| Special Educational Support Requirements | N/A |
| Known Medical/Physical/Behavioural Conditions | None. No known medical, physical or behavioural conditions and no allergies. |

**兴趣（可选，都可填 N/A）**：Sports Teams / Swimming Times / Representative Teams / Music / Performing Arts / Other Hobbies

| 字段 | 填 |
|---|---|
| Reason for Enquiry | **Relocation - Other** |
| Additional Applicant Notes | Relocating from Istanbul, Turkiye to Dubai in late January 2027. Father is employed by Huawei Technology in Business Bay; the family intends to live in Dubai Creek Harbour. Chengze has not attended a nursery to date. He will start at a nursery in Creek Harbour in March 2027 as a transition before FS1 in September 2027. |
| Staff Application | No |

## 文件上传（4 个必传 + 3 个可后补）

| 字段 | 文件 | 状态 |
|---|---|---|
| Birth Certificate * | birth_cert.pdf | 已备 |
| Passport * | passport.pdf | 已备 |
| Recent Passport Style Photograph * | photo.pdf | 已备 |
| End of Year Academic Report | — | 未就读，留空或上传一页说明 |
| Emirates ID | — | 海外申请人可入学首日补交 |
| UAE Visa | — | 海外申请人可入学首日补交 |
| Reports from outside agencies | — | 不适用 |

三个 PDF 在我这边：`/root/dess_docs/{birth_cert,passport,photo}.pdf`——需要的话我直接发微信给你，你在自己电脑上上传。

---

## 为什么最后两个动作必须你亲自做

1. **文件上传控件**：iSAMS 的 `ngf-select` 是 Angular 的浏览器原生文件选择器，不接受程序化注入（我实测：文件能被塞进控件，但 Angular 模型读不到，控件不认）——这是刻意的安全设计。
2. **reCAPTCHA**：提交前有 Google reCAPTCHA 验证（`isRecaptchaEnabled`），自动化无法通过——防止 AI 代交申请，也保护你孩子的证件不被批量抓取。

**结论**：内容我已 100% 填好并验证（第 1、2、3 步全部字段通过 Angular 校验），你只需在自己的浏览器里：照抄 → 传 3 个 PDF → 点 Submit（过 reCAPTCHA）。约 10 分钟。